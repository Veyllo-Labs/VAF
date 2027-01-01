# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
VAF Smart AutoSuggest - Inline word completion like Google Search
Cross-Platform: Windows, macOS, Linux

The learned corpus is made of what a person TYPED, so it belongs to that person: one corpus per
account (`autosuggest_for`), written encrypted and owner-only like the chats it was learned from
(vaf/core/data_files.py). Several processes keep a copy of the machine owner's (the service, each
terminal), so a copy is only ever the file as it was last read plus what was learned here since:
whatever another process forgot is gone from it with the next look (`_join_file`, `_behind`).
Measured before: the web server learned every message of every account into one shared file (0644,
plaintext) and answered every connection's suggestion request from it, so a word one person had
typed - a name, an address, a password - could be offered to another.
"""
import contextlib
import json
import logging
import os
import threading
import time
import re
from pathlib import Path
from typing import Optional, List, Dict, Set
from collections import Counter
from prompt_toolkit.auto_suggest import AutoSuggest, Suggestion
from prompt_toolkit.document import Document
from prompt_toolkit.buffer import Buffer

logger = logging.getLogger(__name__)


class SmartAutoSuggest(AutoSuggest):
    """
    Intelligent inline autocomplete that suggests the next word(s).
    
    Features:
    - Learns from user input history
    - Suggests common phrases and commands
    - Context-aware suggestions
    - Cross-platform (Windows, macOS, Linux)
    
    Usage:
        session = PromptSession(auto_suggest=SmartAutoSuggest())
    """
    
    # Common phrases for coding/AI assistants
    COMMON_PHRASES = {
        # English
        "how": ["how do I", "how can I", "how to"],
        "can": ["can you", "can you help", "can you show me"],
        "what": ["what is", "what are", "what does"],
        "where": ["where is", "where are", "where can I find"],
        "show": ["show me", "show me the", "show me how to"],
        "create": ["create a", "create a new", "create a function"],
        "add": ["add a", "add a new", "add a function"],
        "fix": ["fix the", "fix this", "fix the bug"],
        "find": ["find the", "find all", "find files"],
        "list": ["list all", "list the", "list files in"],
        "count": ["count the", "count files", "count files in"],
        "read": ["read the", "read file", "read the file"],
        "write": ["write a", "write a function", "write code"],
        "explain": ["explain this", "explain the", "explain how"],
        "help": ["help me", "help me with", "help me understand"],
        "please": ["please help", "please show", "please explain"],
        
        # German
        "wie": ["wie viele", "wie kann ich", "wie geht"],
        "was": ["was ist", "was sind", "was bedeutet"],
        "wo": ["wo ist", "wo sind", "wo finde ich"],
        "kannst": ["kannst du", "kannst du mir", "kannst du mir helfen"],
        "zeige": ["zeige mir", "zeige mir die", "zeige mir alle"],
        "erstelle": ["erstelle eine", "erstelle einen", "erstelle ein"],
        "finde": ["finde alle", "finde die", "finde dateien"],
        "lies": ["lies die", "lies datei", "lies die datei"],
        "erkläre": ["erkläre mir", "erkläre das", "erkläre wie"],
        "hilf": ["hilf mir", "hilf mir bei", "hilf mir mit"],
        "bitte": ["bitte hilf", "bitte zeige", "bitte erkläre"],
    }
    
    # Common completions for specific patterns
    PATTERN_COMPLETIONS = {
        r"files? in (\w+)$": "folder",
        r"in my (\w+)$": " folder",
        r"in meinem (\w+)$": " ordner",
        r"the (\w+) file$": "s",
        r"die (\w+) datei$": "en",
        r"how many$": " files",
        r"wie viele$": " dateien",
        r"create a$": " function",
        r"write a$": " script",
        r"show me$": " the",
        r"zeige mir$": " die",
    }
    
    def __init__(self, history_file: Path = None):
        """
        Initialize SmartAutoSuggest.
        
        Args:
            history_file: Path to store learned phrases (optional)
        """
        self.learned_phrases: Dict[str, Counter] = {}
        self.history_file = history_file or (Path.home() / ".vaf" / "autosuggest.json")
        # Held while the corpus changes or is copied, for milliseconds: `learn` takes a bounded
        # text. Never while a file is read or written.
        self._save_lock = threading.RLock()
        # One write at a time, its copy taken inside: a write that copied the corpus before a
        # forget would otherwise end after the forget's own and put the value back into the file.
        self._write_lock = threading.Lock()
        self._save_timer = None
        self._failed_writes = 0
        self._said_closed = False
        # What was learned here and is not in the file yet; `learned_phrases` holds it too.
        self._unsaved: Dict[str, Counter] = {}
        # Parts of forgotten values, until a write without them has reached the file.
        self._forget_in_file: Set[str] = set()
        self._changed = False           # the corpus differs from the file
        # The file as this copy last read or wrote it (`_file_state`); None: never read.
        self._seen: Optional[tuple] = None
        self._catching_up = False
        # The file that could not be read, and when to try it again.
        self._unreadable, self._read_again_at = None, 0.0
        self._load_learned()
    
    def _load_learned(self):
        """Load learned phrases from file. When the file is there but cannot be read now, what
        this process learns is not written over it (`_join_file`)."""
        self._join_file()

    def _file_state(self) -> Optional[tuple]:
        """What tells one version of the file from the next (each write is a new file); () for no
        file, None when nobody can say. A volume without inodes (FAT, some network shares) gives
        the same number for every file: date and size alone tell there."""
        try:
            found = os.stat(self.history_file)
            return found.st_mtime_ns, found.st_size, found.st_ino
        except FileNotFoundError:
            return ()
        except OSError:
            return None

    def _stored_phrases(self) -> Optional[Dict[str, Counter]]:
        """What the file holds (a plaintext file from before encryption still opens); None when
        it is there but gives no word list now: in use by another program, its key is not here,
        or damaged (`_is_damaged`)."""
        try:
            from vaf.core import data_files
            return self._parsed(data_files.read_bytes(self.history_file))
        except Exception:
            return None

    @staticmethod
    def _parsed(raw: bytes) -> Dict[str, Counter]:
        """The word list in the bytes of a file. Raises for anything else."""
        data = json.loads(raw.decode("utf-8")) if raw else {}
        if not isinstance(data, dict) or not all(
                isinstance(words, dict) and all(isinstance(n, int) for n in words.values())
                for words in data.values()):
            raise ValueError("no word list")
        return {k: Counter(v) for k, v in data.items()}

    def _is_damaged(self) -> bool:
        """Whether the file was read and is no word list, so that waiting for it is in vain. Not a
        file that cannot be read now, and not one that cannot be opened: whether its key is not here
        or its bytes are wrong looks the same, and the key can come back. NAMED BOUNDARY: words
        learned beside such a file are kept in this process only, and the log says so once."""
        from vaf.core import data_files
        from vaf.core.secure_store import read_past_a_writer
        try:
            raw = read_past_a_writer(self.history_file)
        except OSError:
            return False
        try:
            raw = data_files.decrypt_bytes(raw)
        except Exception:
            if not self._said_closed:
                self._said_closed = True
                logger.warning("The learned words in %s cannot be opened with the key that is here, so "
                               "new words are not stored. If the key does not come back, move this "
                               "file to another folder: VAF then starts a new list.", self.history_file)
            return False
        try:
            self._parsed(raw)
        except Exception:
            return True
        return False

    # The learned corpus grows without bound (measured on a real install:
    # 2.5 MB / 48k prefixes), and writing it costs ~140 ms. `learn()` used to
    # do that SYNCHRONOUSLY on every submitted line - in the classic prompt,
    # in the web server, and it would have frozen the full-screen app for that
    # long on every Enter. The write is debounced onto one daemon thread; the
    # in-memory corpus is updated immediately either way, so a suggestion is
    # never stale, only the file lags by a couple of seconds.
    SAVE_DEBOUNCE_SECONDS = 3.0
    # A write that did not work is tried again by itself: a full disk or a program that holds the
    # file would otherwise keep the words out of it until somebody types again. The last wait
    # repeats.
    WRITE_AGAIN_SECONDS = (3.0, 30.0, 300.0)

    def _save_learned(self):
        """Persist the learned corpus - debounced, never on the caller's thread."""
        self._write_in(self.SAVE_DEBOUNCE_SECONDS)

    def _write_in(self, seconds: float):
        with self._save_lock:
            if self._save_timer is not None:
                self._save_timer.cancel()
            timer = threading.Timer(seconds, self._write_learned)
            timer.daemon = True
            self._save_timer = timer
            timer.start()

    def _write_again(self):
        """After a write that did not work. A write that waits already (something was learned
        meanwhile) comes sooner and is the next try."""
        with self._save_lock:
            waits = self.WRITE_AGAIN_SECONDS
            seconds = waits[min(self._failed_writes, len(waits) - 1)]
            self._failed_writes += 1
            if self._save_timer is None and (self._changed or self._forget_in_file):
                self._write_in(seconds)

    def flush(self):
        """Write pending learning out NOW (call on a clean shutdown)."""
        with self._save_lock:
            if self._save_timer is not None:
                self._save_timer.cancel()
                self._save_timer = None
        self._write_learned()

    def _join_file(self) -> bool:
        """Bring the corpus up to the file: what the file holds now and what was learned here
        since the last write, without what was forgotten here. Nothing is read while the file is
        the one already seen. False when it cannot be read: then it must not be written either.
        Called with `_write_lock` held (but for the first load), never with `_save_lock`, which is
        not held while a file is read."""
        state = self._file_state()
        if state is not None and state == self._seen:
            return True
        stored = self._stored_phrases()
        if stored is None:
            return False
        with self._save_lock:
            for prefix, words in self._unsaved.items():
                stored.setdefault(prefix, Counter()).update(words)
            self.learned_phrases, self._seen = stored, state
            self._changed = bool(self._unsaved)
            self._strike(self._forget_in_file)
        return True

    @contextlib.contextmanager
    def _only_writer(self):
        """Nobody else, in this process or another, reads and rewrites the file meanwhile: a write
        that read the file before a forget in another process and ended after it would put the
        value back. Without the lock file (a read-only folder, a timeout) the write goes on."""
        from vaf.core.secure_store import _get_filelock_cls
        with self._write_lock:
            lock = None
            try:
                self.history_file.parent.mkdir(parents=True, exist_ok=True)
                lock = _get_filelock_cls()(f"{self.history_file}.lock", timeout=10)
                lock.acquire()
            except Exception:
                lock = None
            try:
                yield
            finally:
                if lock is not None:
                    lock.release()

    def _write_learned(self):
        """Bring the file up to what is known here. What does not work now is tried again later
        (`_write_again`), on the timer's thread: nobody who types waits for it. A damaged file is
        kept under another name before a new one is written. NAMED BOUNDARY: nobody can tell what
        is in that copy, so a credential forgotten later stays in it, sealed like the file."""
        with self._save_lock:
            self._save_timer = None
        with self._only_writer():
            if not self._join_file() and not self._without_the_damaged():
                self._write_again()
                return
            with self._save_lock:
                if not self._changed:
                    self._failed_writes = 0
                    self._forget_in_file = set()
                    return
                data = {k: dict(v) for k, v in self.learned_phrases.items()}
                saving, self._unsaved = self._unsaved, {}
                forgotten = set(self._forget_in_file)
                self._changed = False
            try:
                # Atomic (never a half-written corpus), encrypted, owner-only.
                from vaf.core import data_files
                data_files.write_json_atomic(self.history_file, data)
            except Exception:
                with self._save_lock:       # for the next write; what was forgotten goes out then
                    for prefix, words in saving.items():
                        self._unsaved.setdefault(prefix, Counter()).update(words)
                    self._changed = True
                self._write_again()
                return
            with self._save_lock:
                self._failed_writes = 0
                self._forget_in_file -= forgotten
                self._seen = self._file_state()

    def _without_the_damaged(self) -> bool:
        """Put a damaged file aside, when there is something to write. False when the file must
        stay as it is, or when it cannot be moved."""
        with self._save_lock:
            if not self._changed:
                return False
        if not self._is_damaged():
            return False
        from vaf.core.secure_store import set_aside
        try:
            kept = set_aside(self.history_file, "damaged")
        except OSError:
            return False
        logger.warning("The learned words in %s are damaged. The file is kept as %s, and a new one "
                       "is written.", self.history_file.name, kept.name)
        return self._join_file()

    # How long a file that could not be read is left alone, unless it changes.
    READ_AGAIN_SECONDS = 30.0

    def _behind(self) -> bool:
        """Whether the file is not the one this copy knows: another process learned or forgot
        something. One look at the file's date, for every key typed; the file itself is read on a
        thread of its own. A file that cannot be read (its key is gone, a program holds it) leaves
        the copy with what it knows and is tried again later or when it changes. What was
        forgotten here left the copy at once; what another process forgot meanwhile is then only
        gone after the next read. After a load that was refused the next write joins the file."""
        state = self._file_state()
        if self._seen is None or state == self._seen:
            return False
        if state == self._unreadable and time.monotonic() < self._read_again_at:
            return False
        if not self._catching_up:
            self._catching_up = True
            threading.Thread(target=self._catch_up, daemon=True, name="vaf-autosuggest-read").start()
        return True

    def _catch_up(self):
        try:
            with self._write_lock:
                state = self._file_state()
                if not self._join_file():
                    self._read_again_at = time.monotonic() + self.READ_AGAIN_SECONDS
                    self._unreadable = state
        finally:
            self._catching_up = False
    
    def learn(self, text: str):
        """Learn from user input to improve suggestions."""
        words = _words_to_learn(text)
        if words:
            with self._save_lock:
                self._add(words)

    def _add(self, words: List[Optional[str]]):
        """Count the word sequences of one text, with `_save_lock` held. None is a word that was
        forgotten: nothing is learned across it."""
        for phrases in (self.learned_phrases, self._unsaved):
            for prefix, next_word in zip(words, words[1:]):
                if prefix is not None and next_word is not None:
                    phrases.setdefault(prefix, Counter())[next_word] += 1

            # Also learn 2-word prefixes
            for first, second, next_word in zip(words, words[1:], words[2:]):
                if first is not None and second is not None and next_word is not None:
                    phrases.setdefault(f"{first} {second}", Counter())[next_word] += 1

        self._changed = True
        self._save_learned()
    
    def forget(self, values) -> bool:
        """Drop every learned word that carries one of `values` (a credential the person handed
        over in the chat, vaf/core/forget_secrets.py) - as a prefix, inside a two-word prefix,
        or as a suggested next word. Out of the file too, whichever process wrote it there. True
        when this copy held one."""
        parts = _parts_to_forget(values)
        if not parts:
            return False
        with self._save_lock:
            self._forget_in_file |= parts
            dropped = self._strike(parts)
        self.flush()
        return dropped

    def _strike(self, parts: Set[str]) -> bool:
        """Take every word that carries one of `parts` out of the corpus, with `_save_lock`
        held. Writes nothing. True when something was dropped."""
        def carries(text: str) -> bool:
            return any(part in text for part in parts)

        dropped = False
        for phrases in (self.learned_phrases, self._unsaved) if parts else ():
            for prefix in list(phrases):
                if carries(prefix):
                    del phrases[prefix]
                    dropped = True
                    continue
                nexts = phrases[prefix]
                for word in [w for w in nexts if carries(w)]:
                    del nexts[word]
                    dropped = True
        self._changed = self._changed or dropped
        return dropped

    def still_knows(self, text: str) -> bool:
        """Whether a typed line is still in the corpus word for word: not when one of its words
        was forgotten, in this process or another. A line of one word leaves nothing in the corpus
        to know it by, so the answer is no."""
        words = _words_to_learn(text)
        return (len(words) > 1 and len(text) <= LEARN_CHARS and not self._behind()
                and all(b in self.learned_phrases.get(a, ()) for a, b in zip(words, words[1:])))

    def suggest(self, text: str) -> Optional[str]:
        """The suggestion for `text`, as a plain string.

        The lane-agnostic entry point: prompt_toolkit wants a `Suggestion`
        object, the full-screen app wants a `str` for its own ghost text.
        Without this, one of them would have to reach into a private method.

        Never raises for a word learned or forgotten on another thread meanwhile: that lookup has
        no suggestion, and neither has one while the file has news from another process. The
        terminal app calls this on its own thread with every key, the web server on a worker. In
        the terminal it costs less than one frame: 1.6 ms for a word that matches nothing at
        48,000 learned prefixes, 8.4 ms at 200,000.
        """
        if not text or len(text) < 2 or self._behind():
            return None
        try:
            return self._get_best_suggestion(text)
        except (RuntimeError, KeyError, IndexError):  # the corpus changed under the lookup
            return None

    def get_suggestion(self, buffer: Buffer, document: Document) -> Optional[Suggestion]:
        """prompt_toolkit's shape, delegating to `suggest`."""
        found = self.suggest(document.text_before_cursor)
        return Suggestion(found) if found else None
    
    def _get_best_suggestion(self, text: str) -> Optional[str]:
        """Find the best suggestion for the given text."""
        text_lower = text.lower()
        
        # 1. Check pattern-based completions
        for pattern, completion in self.PATTERN_COMPLETIONS.items():
            if re.search(pattern, text_lower):
                return completion
        
        # 2. Get the last word(s)
        words = text_lower.split()
        if not words:
            return None
        
        last_word = words[-1]
        last_two_words = " ".join(words[-2:]) if len(words) >= 2 else None
        
        # 3. Check if we're in the middle of typing a word
        # (if text doesn't end with space, we're still typing)
        is_typing_word = not text.endswith(' ')
        
        if is_typing_word:
            # Complete the current word
            return self._complete_word(text_lower, last_word)
        else:
            # Suggest next word
            return self._suggest_next_word(last_word, last_two_words)
    
    def _complete_word(self, text: str, partial_word: str) -> Optional[str]:
        """Complete a partially typed word."""
        if len(partial_word) < 2:
            return None
        
        # Check common phrases that start with this word
        if partial_word in self.COMMON_PHRASES:
            phrases = self.COMMON_PHRASES[partial_word]
            if phrases:
                # Return the rest of the first phrase
                first_phrase = phrases[0]
                if first_phrase.startswith(partial_word):
                    return first_phrase[len(partial_word):]
        
        # Check if any phrase starts with this partial word
        for word, phrases in self.COMMON_PHRASES.items():
            if word.startswith(partial_word) and word != partial_word:
                # Complete to the full word + phrase
                return word[len(partial_word):]
        
        # Check learned phrases
        for prefix in self.learned_phrases:
            if prefix.startswith(partial_word) and prefix != partial_word:
                return prefix[len(partial_word):]
        
        return None
    
    def _suggest_next_word(self, last_word: str, last_two_words: str = None) -> Optional[str]:
        """Suggest the next word based on context."""
        
        # 1. Check learned phrases (2-word prefix first for better context)
        if last_two_words and last_two_words in self.learned_phrases:
            suggestions = self.learned_phrases[last_two_words]
            if suggestions:
                most_common = suggestions.most_common(1)[0][0]
                return most_common
        
        # 2. Check learned phrases (1-word prefix)
        if last_word in self.learned_phrases:
            suggestions = self.learned_phrases[last_word]
            if suggestions:
                most_common = suggestions.most_common(1)[0][0]
                return most_common
        
        # 3. Check common phrases
        if last_word in self.COMMON_PHRASES:
            phrases = self.COMMON_PHRASES[last_word]
            if phrases:
                first_phrase = phrases[0]
                # Return the part after the prefix word
                if first_phrase.startswith(last_word + " "):
                    return first_phrase[len(last_word) + 1:]
                elif first_phrase.startswith(last_word):
                    return first_phrase[len(last_word):]
        
        return None


class CombinedAutoSuggest(AutoSuggest):
    """
    The terminals' suggester: the machine owner's corpus, then the lines typed in this run.
    The corpus is this process's one copy (`autosuggest_for`), the one a forget reaches.
    """
    
    def __init__(self):
        from vaf.core.config import get_local_admin_scope_id
        self.smart = autosuggest_for(get_local_admin_scope_id())
        self.history_suggestions: List[str] = []
    
    def add_to_history(self, text: str, learn: bool = True):
        """Add text to history and learn from it. `learn=False` when another process learns it: a
        terminal attached to the service sends it the line, and the service's words reach this
        copy through the file. Learned here as well, a credential in it could be written back
        after the service forgot it."""
        if text and len(text) > 3:
            self.history_suggestions.insert(0, text)
            # Keep last 100 entries
            self.history_suggestions = self.history_suggestions[:100]
            if learn:
                self.smart.learn(text)
    
    def suggest(self, text: str) -> Optional[str]:
        """Learned corpus first, then this run's own history."""
        if not text:
            return None
        found = self.smart.suggest(text)
        if found:
            return found
        lowered = text.lower()
        for entry in self.history_suggestions:
            if (entry.lower().startswith(lowered) and entry != text
                    and self.smart.still_knows(entry)):
                return entry[len(text):]
        return None

    def flush(self):
        self.smart.flush()

    def get_suggestion(self, buffer: Buffer, document: Document) -> Optional[Suggestion]:
        """prompt_toolkit's shape, delegating to `suggest`."""
        found = self.suggest(document.text_before_cursor)
        return Suggestion(found) if found else None


# ═══════════════════════════════════════════════════════════════════════════════
# USAGE EXAMPLE
# ═══════════════════════════════════════════════════════════════════════════════

# A text is learned up to here. What somebody types is far shorter; a pasted file of 20 MB kept
# the web server's one worker, and with it every other account's suggestions, busy for 7 s.
LEARN_CHARS = 20_000


def _words_to_learn(text: str) -> List[Optional[str]]:
    """The words of a text, whole ones only: half a credential would not be found again when the
    credential is forgotten."""
    if not text or len(text) < 3:
        return []
    if len(text) > LEARN_CHARS:
        end = LEARN_CHARS
        while end and not text[end].isspace():
            end -= 1
        text = text[:end]
    return text.lower().split()


def _parts_to_forget(values) -> Set[str]:
    return {w for v in values for w in str(v or "").lower().split() if len(w) >= 4}


_per_account: Dict[str, SmartAutoSuggest] = {}
_per_account_lock = threading.Lock()
# One lock per corpus while it is read from its file, so that nobody waits for another account's.
_loading: Dict[str, threading.Lock] = {}


class TypedLine:
    """A sent message on its way into its account's corpus.

    Made when the message arrives and learned later, on a worker, which can be busy for as long as
    a file takes to read. A credential in the message may be forgotten before that, so the forget
    reaches in here (`_forget_listener`) and strikes the value out of what is still waiting:
    nothing forgotten can be learned afterwards, and nothing has to remember what was forgotten.
    The words leave this object under the corpus lock, so a forget finds them either here or in
    the corpus."""

    _waiting: "Set[TypedLine]" = set()
    _guard = threading.Lock()

    def __init__(self, user_scope_id: Optional[str], text: str):
        self._scope = user_scope_id
        self._key = str(autosuggest_file(user_scope_id) or "")
        self._words = _words_to_learn(text) if self._key else []
        if self._words:
            with TypedLine._guard:
                TypedLine._waiting.add(self)

    def _take(self) -> List[Optional[str]]:
        with TypedLine._guard:
            TypedLine._waiting.discard(self)
            words, self._words = self._words, []
        return words

    def learn(self) -> None:
        try:
            suggester = autosuggest_for(self._scope) if self._words else None
            if suggester is not None:
                with suggester._save_lock:
                    suggester._add(self._take())
        finally:
            self._take()

    @classmethod
    def strike(cls, user_scope_id: Optional[str], values) -> None:
        """Take what carries one of `values` out of the account's waiting messages."""
        key, parts = str(autosuggest_file(user_scope_id) or ""), _parts_to_forget(values)
        with cls._guard:
            for line in cls._waiting:
                if line._key == key and parts:
                    line._words = [None if w is None or any(p in w for p in parts) else w
                                   for w in line._words]


def autosuggest_file(user_scope_id: Optional[str]) -> Optional[Path]:
    """Where an account's learned corpus lives, or None for a caller with no account.

    The machine owner keeps `autosuggest.json` in the VAF directory, the file the terminal lanes
    (`vaf run`, the TUI) have always used, because they ARE the owner. Every other account gets
    its own file under `autosuggest/`."""
    scope = str(user_scope_id or "").strip()
    if not scope:
        return None
    from vaf.core.config import get_local_admin_scope_id
    from vaf.core.platform import Platform
    if scope == str(get_local_admin_scope_id()).strip():
        return Platform.vaf_dir() / "autosuggest.json"
    from vaf import PathEscape, safe_entry_name
    try:
        return Platform.vaf_dir() / "autosuggest" / f"{safe_entry_name(scope)}.json"
    except PathEscape:
        return None


def autosuggest_for(user_scope_id: Optional[str]) -> Optional[SmartAutoSuggest]:
    """The account's own suggester: it learns from what this account types and suggests only
    that. None for a caller with no account, which then neither learns nor gets suggestions."""
    path = autosuggest_file(user_scope_id)
    if path is None:
        return None
    key = str(path)
    with _per_account_lock:
        found = _per_account.get(key)
        loading = _loading.setdefault(key, threading.Lock())
    if found is not None:
        return found
    with loading:
        found = _per_account.get(key)
        if found is None:
            found = _per_account[key] = SmartAutoSuggest(path)
        return found


def _forget_listener(env=None, user_scope_id=None, transcript_scrubbed=False, **_):
    """A credential forgotten in a chat leaves the account's word corpus too."""
    if transcript_scrubbed or not env:
        return
    from vaf.core.config import get_local_admin_scope_id
    scope = user_scope_id or get_local_admin_scope_id()
    TypedLine.strike(scope, env.values())  # first: what is learned meanwhile is in the corpus then
    suggester = autosuggest_for(scope)
    if suggester is not None:
        suggester.forget(env.values())


def _register_forget_listener() -> None:
    try:
        from vaf.core.forget_secrets import add_listener
        add_listener(_forget_listener)
    except Exception:
        pass


_register_forget_listener()


def create_autosuggest() -> CombinedAutoSuggest:
    """
    Factory function to create the best autosuggest for VAF.
    
    Usage:
        from vaf.cli.autosuggest import create_autosuggest
        
        session = PromptSession(
            auto_suggest=create_autosuggest()
        )
    """
    return CombinedAutoSuggest()

