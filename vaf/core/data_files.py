# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Encrypted-at-rest JSON and text files: one writer, one reader, one key.

Five stores held the user's conversations in plaintext on disk - chat sessions,
context archives, handoff bundles, the sub-agent queue and the per-session
working memory - and each had hand-rolled its own write path (three different
temp-and-rename dances, one that was not atomic at all, none of them setting a
file mode). This module is the single seam they now share.

## What it protects, stated honestly

The key is machine-held (see `vaf.core.data_keyring`), because the agent has to
keep working after a reboot without anyone typing a password. So this is not a
defence against someone who is already running code as you. It IS a defence
against everything that moves the FILES without the key: a stolen or discarded
disk whose keyring sits elsewhere, a backup or a cloud sync, a support archive,
a copied directory, another local account.

## Optional, and readable both ways

`file_encryption_enabled` (default true) decides what NEW writes look like.
Reading never depends on it: a file without the magic prefix is plaintext and
is returned as-is. That gives three properties the product and embedders need:

- chats written before this existed keep opening, forever;
- turning the setting off writes plaintext again, and the encrypted files
  already on disk still open (the key stays in the ring);
- an embedder chooses per deployment - encrypt the end user's chats, or don't,
  because their own storage layer already does it.

Format: `VAFENC1:` ‖ 12-byte nonce ‖ AES-256-GCM ciphertext. The container is
the one `vaf/memory/crypto.py` already ships for the profile cache, deliberately
reused rather than re-invented; the key differs, so the two lanes stay separable.
"""
from __future__ import annotations

import hashlib
import json
import logging
import secrets
import threading
from pathlib import Path
from typing import Any, Optional

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from vaf.core.config import Config
from vaf.core.secure_store import (_atomic_write_bytes, harden_dir, harden_path,
                                   read_past_a_writer)

logger = logging.getLogger("vaf.core.data_files")

# Same container as the memory profile cache. Pinned in tests/test_persisted_format_tags.py.
FILE_MAGIC = b"VAFENC1:"
_NONCE_SIZE = 12
_KEY_NAME = "file_store_encryption_key"

_key_cache: Optional[bytes] = None
_key_lock = threading.Lock()


def _key() -> bytes:
    """The file-store key. Refuses to mint one while ciphertext exists.

    A missing ring entry means "fresh install" only if there is nothing on disk
    that was written under an older key. If encrypted files ARE there and the
    entry is gone (a restored backup without its keyring, a deleted
    data_keys.enc), minting would answer every read with garbage and every write
    would then overwrite the still-recoverable original. So that combination is
    a hard error, not a warning in a log nobody reads.
    """
    global _key_cache
    with _key_lock:
        if _key_cache is None:
            from vaf.core.data_keyring import get_data_key, peek_data_secret, ring_exists
            if ring_exists() and not peek_data_secret(_KEY_NAME) and _encrypted_files_exist():
                # A ring that holds other keys but lost THIS one is corruption, not
                # a fresh install: minting here would answer every existing file
                # with garbage and the next write would overwrite the original.
                # (A ring that is missing entirely cannot be told apart from a
                # first run; that case is caught on READ, where decrypt_bytes
                # raises "intact but locked" instead of returning an empty chat.)
                raise RuntimeError(
                    "Encrypted files exist but the file-store key is missing from the "
                    "keyring. Restore data_keys.enc, its .key.json sibling and the "
                    "machine KEK together - minting a new key here would make the "
                    "existing data permanently unreadable."
                )
            _key_cache = get_data_key(_KEY_NAME)
        return _key_cache


def _head(path: Path) -> bytes:
    """The first bytes of a store file, enough to tell whether it is encrypted."""
    def read() -> bytes:
        with open(path, "rb") as handle:
            return handle.read(len(FILE_MAGIC))

    return read_past_a_writer(path, read)


def _encrypted_files_exist() -> bool:
    """Cheap probe: does any store already hold a VAFENC1 file?

    The stores are the ones the at-rest sweep encrypts, from the same list
    (vaf/core/data_stores.py, `sealed`). A hand list here had fallen behind it:
    a machine whose only ciphertext was an archived chat, a room or a word list
    looked like a fresh install, and a key would have been minted over it.

    Only stores of this installation are in that list, never a folder VAF was started in:
    ciphertext there can be another installation's (a checkout shared between homes), and
    counting it would refuse this one its own key.

    A failure to list the stores propagates: read as "nothing there", it would let
    `_key` mint a key over ciphertext that exists.
    """
    from vaf.core.data_stores import sealed_trees
    for root, patterns in sealed_trees().values():
        for path in (p for pattern in patterns for p in root.glob(pattern)):
            try:
                if _head(path) == FILE_MAGIC:
                    return True
            except OSError:
                continue
    return False


def reset_key_cache() -> None:
    """Testing hook: forget the cached key so a patched keyring takes effect."""
    global _key_cache
    with _key_lock:
        _key_cache = None


def encryption_enabled() -> bool:
    """Whether NEW writes are encrypted. Reading tolerates both either way."""
    try:
        return bool(Config.get("file_encryption_enabled", True))
    except Exception:
        return True


def allow_plaintext_at_rest() -> bool:
    """Whether a file WITHOUT the magic prefix is still accepted on read.

    The tolerant reader is what lets chats written before encryption keep
    opening, and it has to exist during a migration. Left on forever it is a
    downgrade path: anyone who can write into the store replaces a record with
    plaintext, and the reader takes it - which defeats the AEAD by never
    presenting a ciphertext to authenticate. A truncated file is likewise
    indistinguishable from a plaintext one.

    So this is a THIRD state, not a second: write-encrypted while still reading
    both, then read-only-ciphertext once a full pass has found nothing plain
    left. The ordered states are the ones the AWS Database Encryption SDK
    defines, and the sweep flips this automatically after a clean pass.

    Except in the mode where plaintext is the POINT. With
    `file_encryption_enabled = false` every new write is plaintext by choice, so
    refusing to read plaintext would mean the store cannot read what it just
    wrote. The two settings are not independent: enforcement is a statement
    about a store that is fully encrypted, and switching writes back to
    plaintext ends that state. Without this the documented "switch it off and
    everything still works" is false on any installation the sweep has already
    tightened - which, after one clean pass, is all of them.
    """
    try:
        if not encryption_enabled():
            return True
        return bool(Config.get("allow_plaintext_at_rest", True))
    except Exception:
        return True


def is_encrypted(data: bytes) -> bool:
    return bool(data) and data.startswith(FILE_MAGIC)


def encrypt_bytes(plaintext: bytes) -> bytes:
    nonce = secrets.token_bytes(_NONCE_SIZE)
    return FILE_MAGIC + nonce + AESGCM(_key()).encrypt(nonce, plaintext, None)


def decrypt_bytes(data: bytes) -> bytes:
    """Decrypt, or pass plaintext through unchanged.

    A file without the magic prefix predates encryption (or was written with the
    setting off) and is returned as it is - that tolerance is what lets old chats
    keep opening. A file WITH the prefix that fails to decrypt raises: silently
    answering "empty chat" would look exactly like data loss to the user, and
    would invite a save that overwrites the still-recoverable ciphertext.
    """
    if not data:
        return b""
    if not is_encrypted(data):
        if not allow_plaintext_at_rest():
            raise ValueError(
                "This store is enforced: a file without the encryption header is "
                "either a downgrade attempt or a truncated write, and is refused "
                "rather than read. Set allow_plaintext_at_rest to true if you "
                "deliberately keep plaintext records."
            )
        return data
    body = data[len(FILE_MAGIC):]
    nonce, ciphertext = body[:_NONCE_SIZE], body[_NONCE_SIZE:]
    try:
        return AESGCM(_key()).decrypt(nonce, ciphertext, None)
    except Exception as e:
        raise ValueError(
            "Encrypted file could not be decrypted with the current key. The data "
            "is intact but locked - restore the keyring (data_keys.enc + its "
            "wrapped DEK + the machine KEK) rather than deleting the file."
        ) from e


# How many encrypted files of a store are tried before its answer counts; the newest ones,
# because a store can hold thousands.
_PROBE_FILES = 8


def key_opens_other_files(path) -> bool:
    """Asked about ciphertext that would not open: does the key open the files around it?

    True means `path` looks like the one file under another key. False means no key works here
    (a locked keyring, a lost key, a key nothing was written under yet), and then every file
    is intact and must stay where it is. The first store that holds ciphertext decides, the
    chats before anything else, by its newest files.

    So after a key was REPLACED the answer is False only until the first new chat: from then
    on every older file looks foreign. That is good enough for the one caller, the working
    memory (vaf/core/main_persistence.py), which keeps such a file under another name and
    holds scratch state. It is not good enough to delete a file by, or to judge a chat.

    The working memory comes last and answers only on an installation that keeps nothing
    else, such as an embedded agent without stored chats. There only files OLDER than `path`
    count: VAF writes such files by itself at every start, under whatever key it has, and
    those say nothing about the files that were there before.
    """
    from vaf.core.data_stores import sealed_trees
    try:
        _key()      # once per question: a locked keyring may ask a person each time
    except Exception:
        return False
    try:
        asked = Path(path).stat().st_mtime
    except FileNotFoundError:
        asked = float("inf")    # somebody moved it meanwhile; it was no reason to doubt the key
    trees = sealed_trees()
    for name in sorted(trees, key=lambda name: name == "main"):
        root, patterns = trees[name]
        files = []
        for found in (p for pattern in patterns for p in root.glob(pattern) if p != Path(path)):
            try:
                files.append((found.stat().st_mtime, found))
            except OSError:
                continue
        if name == "main":
            files = [entry for entry in files if entry[0] < asked]
        tried = 0
        for _mtime, found in sorted(files, reverse=True):
            try:
                if not is_encrypted(_head(found)):
                    continue            # says nothing about the key, and costs no try
                raw = read_past_a_writer(found)
            except OSError:
                continue
            if not is_encrypted(raw):
                continue                # replaced by plain text since its head was read
            try:
                decrypt_bytes(raw)
                return True
            except ValueError:
                tried += 1
            if tried == _PROBE_FILES:
                break
        if tried:
            return False
    return False


# --- file helpers ----------------------------------------------------------

def write_bytes_atomic(path, data: bytes, *, encrypt: Optional[bool] = None) -> None:
    """Encrypt (unless disabled), write atomically, then restrict to 0600."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    harden_dir(path.parent)
    use = encryption_enabled() if encrypt is None else encrypt
    _atomic_write_bytes(path, encrypt_bytes(data) if use else data)
    harden_path(path)


def read_bytes(path) -> bytes:
    """Read and decrypt; b"" when the file does not exist, and only then.

    A file Windows refuses while another lane replaces it is waited for (75 ms at most). One
    that stays refused raises the PermissionError (`read_past_a_writer`): it is there, and a
    caller that took the error for an empty store would write over it."""
    path = Path(path)
    try:
        raw = read_past_a_writer(path)
    except FileNotFoundError:
        return b""
    return decrypt_bytes(raw)


def write_json_atomic(path, payload: Any, *, encrypt: Optional[bool] = None, **dumps_kwargs) -> None:
    dumps_kwargs.setdefault("ensure_ascii", False)
    write_bytes_atomic(path, json.dumps(payload, **dumps_kwargs).encode("utf-8"), encrypt=encrypt)


def read_json(path, default: Any = None) -> Any:
    raw = read_bytes(path)
    if not raw:
        return default
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception as e:
        logger.warning("Unreadable json at %s: %s", path, e)
        return default


def merge_entries(own: list, other: list) -> list:
    """`own` plus the entries of `other` it does not have, compared by content. One that shares
    its id with another entry is kept under a new id, made from its own content, so a merge that
    is repeated finds the entry it already moved instead of adding it again."""
    def text(entry: Any) -> str:
        return json.dumps(entry, sort_keys=True)

    merged, have = list(own), {text(e) for e in own}
    ids = {e["id"] for e in own if isinstance(e, dict) and isinstance(e.get("id"), str)}
    for entry in other:
        content = text(entry)
        if content in have:
            continue
        if isinstance(entry, dict) and isinstance(entry.get("id"), str):
            n, moved = 0, entry
            while moved["id"] in ids and text(moved) not in have:
                moved = dict(entry, id=hashlib.sha256(f"{n}:{content}".encode("utf-8")).hexdigest()[:8])
                n += 1
            if text(moved) in have:
                continue
            entry = moved
            ids.add(entry["id"])
        have.add(text(entry))
        merged.append(entry)
    return merged


def write_text_atomic(path, text: str, *, encrypt: Optional[bool] = None) -> None:
    write_bytes_atomic(path, (text or "").encode("utf-8"), encrypt=encrypt)


def read_text(path, default: str = "") -> str:
    raw = read_bytes(path)
    if not raw:
        return default
    try:
        return raw.decode("utf-8")
    except Exception:
        return default
