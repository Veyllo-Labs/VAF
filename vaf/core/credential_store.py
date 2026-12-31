# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
Secure storage for email credentials (OAuth tokens and IMAP passwords).

Uses OS keyring (Windows Credential Manager, macOS Keychain, Linux Secret Service)
with fallback to an AES-256-GCM encrypted file under Platform.data_dir() when
keyring is unavailable. No credentials are stored in config.json.
"""

import json
import logging
import threading
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Set, Tuple

from vaf.core.config import get_local_admin_scope_id, get_local_admin_username
from vaf.core.path_jail import describe_error
from vaf.core.platform import Platform
from vaf.core.log_helper import append_domain_log_always
from vaf.core.secure_store import SecureBlobStore, keyring_available, keyring_was_used

logger = logging.getLogger("vaf.core.credential_store")

SERVICE_NAME = "vaf-email"
_CREDENTIALS_KEY = "email_credentials_key"  # legacy config key; migrated to a wrapped DEK by secure_store

_store_singleton: Optional[SecureBlobStore] = None
_store_lock = threading.Lock()


def _store() -> SecureBlobStore:
    """Lazily-created encrypted fallback store (path resolved on first use)."""
    global _store_singleton
    if _store_singleton is None:
        with _store_lock:
            if _store_singleton is None:
                _store_singleton = SecureBlobStore(
                    "email", Platform.data_dir() / "email_credentials.enc", _CREDENTIALS_KEY
                )
    return _store_singleton


def _local_admin_scope_id() -> str:
    return get_local_admin_scope_id()


# ── One key builder for every lane ───────────────────────────────────────────────────────────────
# There used to be THREE `_credential_key` functions - here, in vaf/github/credential_github.py and
# in vaf/cloud/credential_cloud.py - written independently, none importing another. Two knew about
# `user_scope_id`; the cloud one had no such parameter at all, which is why the cloud lane keyed per
# NAME while these two keyed per SCOPE, and why a tenant reached the owner's cloud accounts. The one
# copy nobody touched is the one that fell behind, which is the usual direction for a copy.
#
# The lanes differ on FOUR axes, and every one of them was measured from the old functions rather
# than derived by reading. Two would not be guessed: this namespace is literally `email:` even for a
# google_drive provider, and github writes an extra literal segment before a name. They travel as
# DATA below, not as branches - a fourth special case would mean the design is wrong.
#
# The exact strings are frozen in tests/test_credential_key_baseline.py, measured BEFORE this merge.
# A key is not an implementation detail: it is the address of a secret already on disk and in the
# keyring. One character different and the owner's credentials are not migrated, they are gone.
_KEY_PROFILES = {
    #             provider segment   admin form        name prefix
    "email":     (True,              None,             None),
    "github":    (False,             "default",        "user"),
    "cloud":     (True,              None,             None),
    # A person's own credentials for commands (vaf/core/user_secrets.py). No legacy data, so
    # the plainest shape: `secret:<scope>:<name>`, the local admin as `secret:<name>`.
    "secret":    (False,             None,             None),
    # An account's internal values that are no command credential, e.g. its SSH key's
    # passphrase (vaf/core/ssh.py): `ssh:<scope>:<name>`, the local admin as `ssh:<name>`.
    # A namespace of its own keeps them out of the credentials list and out of env_for.
    "ssh":       (False,             None,             None),
}


def build_credential_key(
    account_id: str,
    *,
    namespace: str,
    provider: Optional[str] = None,
    username: Optional[str] = None,
    user_scope_id: Optional[str] = None,
) -> str:
    """Address a stored credential for one account, for one identity.

    IDENTITY IS KEYWORD-ONLY, deliberately. The old cloud signature was
    `(account_id, provider, username)`, so anything identity-shaped could be handed in
    positionally and land in the wrong slot without a word from Python. Making it keyword-only
    deletes that failure mode instead of testing for it - the same lesson as assigning identity
    rather than passing it through.

    Precedence: a scope wins over a name, and the configured local admin's scope collapses to the
    form with no identity segment, because the machine owner's credentials predate scoping and are
    stored unscoped.
    """
    try:
        has_provider, admin_form, name_prefix = _KEY_PROFILES[namespace]
    except KeyError:
        raise ValueError(f"unknown credential namespace {namespace!r}") from None

    safe_id = (account_id or "").strip().lower().replace(" ", "_")
    head = [namespace]
    if has_provider:
        head.append(provider or "")

    if user_scope_id and str(user_scope_id).strip():
        scope_str = str(user_scope_id).strip()
        if scope_str != _local_admin_scope_id():
            return ":".join([*head, scope_str, safe_id])
        return ":".join([*head, admin_form, safe_id]) if admin_form else ":".join([*head, safe_id])

    if username and str(username).strip():
        safe_user = str(username).strip().lower().replace(" ", "_")
        parts = [*head, *( [name_prefix] if name_prefix else [] ), safe_user, safe_id]
        return ":".join(parts)

    return ":".join([*head, admin_form, safe_id]) if admin_form else ":".join([*head, safe_id])


def _credential_key(
    account_id: str,
    provider: str = "email",
    username: Optional[str] = None,
    user_scope_id: Optional[str] = None,
) -> str:
    """Mail/IMAP key. A thin adapter over the shared builder, kept because this lane's callers
    pass `provider` positionally in four places and the signature is not worth churning; the
    KEY LOGIC lives in build_credential_key and exists once.

    IT MUST STAY LOGIC-FREE. An adapter that survives is an invitation to put "just this one
    special case" inside it, and at that moment there are two truths about how a credential is
    addressed again - only disguised, because the file still looks consolidated. If this lane
    ever needs a shape the builder cannot produce, that shape belongs in the builder's profile
    table with the others, or the design is wrong."""
    return build_credential_key(account_id, namespace="email", provider=provider,
                                username=username, user_scope_id=user_scope_id)


def _cred_key_username(username: Optional[str]) -> Optional[str]:
    """Normalize username for credential key lookup: None for local admin (matches storage)."""
    if not username or not str(username).strip():
        return None
    local_admin = get_local_admin_username().lower()
    if str(username).strip().lower() == local_admin:
        return None
    return str(username).strip()


def _cred_key_scope(user_scope_id: Optional[str]) -> Optional[str]:
    """Normalize user_scope_id for credential key: None for local admin scope (legacy key)."""
    if not user_scope_id or not str(user_scope_id).strip():
        return None
    if str(user_scope_id).strip() == _local_admin_scope_id():
        return None
    return str(user_scope_id).strip()


def get_email_credentials(
    account_id: str,
    provider: str = "email",
    username: Optional[str] = None,
    user_scope_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """
    Retrieve stored credentials for an email account.
    Returns dict with either OAuth fields (access_token, refresh_token, expires_at)
    or IMAP field (password). Returns None if not found or on error.
    When username or user_scope_id is set (multi-user mode), credentials are scoped to that user.
    """
    u = _cred_key_username(username)
    s = _cred_key_scope(user_scope_id)
    
    # Provider candidates: some parts of the system use 'gmail'/'microsoft', others use 'email'
    providers_to_try = [provider]
    if provider in ("gmail", "microsoft", "outlook") and "email" not in providers_to_try:
        providers_to_try.append("email")
    elif provider == "email":
        # If we only have 'email', we might also have it under 'gmail' or 'microsoft'
        # but account_id usually tells us. For now, just add them as fallback if needed.
        pass

    # Strict isolation: non-admin scopes must never fall back to admin/legacy keys.
    # Only local-admin context may probe legacy key formats for backward compatibility.
    is_local_admin_context = (s is None and u is None)

    keys_to_try = []
    for p in providers_to_try:
        keys_to_try.append(_credential_key(account_id, p, u, user_scope_id=s))
        if is_local_admin_context:
            safe_id = (account_id or "").strip().lower().replace(" ", "_")
            legacy_admin_key = f"email:{p}:admin:{safe_id}"
            if legacy_admin_key not in keys_to_try:
                keys_to_try.append(legacy_admin_key)
            unscoped_key = f"email:{p}:{safe_id}"
            if unscoped_key not in keys_to_try:
                keys_to_try.append(unscoped_key)

    # Log candidates for debugging
    # append_domain_log_always("backend", f"CRED_LOOKUP account={account_id} candidates={','.join(keys_to_try)}")

    if keyring_available():
        import keyring
        for key in keys_to_try:
            try:
                value = keyring.get_password(SERVICE_NAME, key)
                if value:
                    append_domain_log_always("backend", f"CRED_FOUND_KEYRING key={_mask(key)}")
                    return json.loads(value)
            except Exception as e:
                logger.debug("Keyring get failed for %s: %s", _mask(key), e)
        return None

    data = _store().load()
    for key in keys_to_try:
        raw = data.get(key)
        if raw:
            try:
                append_domain_log_always("backend", f"CRED_FOUND_FALLBACK key={_mask(key)}")
                return json.loads(raw)
            except Exception:
                continue
    return None


def set_email_oauth_tokens(
    account_id: str,
    provider: str,
    access_token: str,
    refresh_token: str,
    expires_at: Optional[float] = None,
    username: Optional[str] = None,
    user_scope_id: Optional[str] = None,
) -> None:
    """Store OAuth tokens for an account. Prefer keyring; fallback to encrypted file. Optional username/user_scope_id for multi-user scope."""
    key = _credential_key(account_id, provider, _cred_key_username(username), user_scope_id=_cred_key_scope(user_scope_id))
    value = json.dumps({
        "access_token": access_token,
        "refresh_token": refresh_token,
        "expires_at": expires_at,
        "type": "oauth",
    })
    if keyring_available():
        try:
            import keyring
            keyring.set_password(SERVICE_NAME, key, value)
            return
        except Exception as e:
            logger.warning("Keyring set failed, using fallback: %s", e)
    _store().update(lambda d: d.__setitem__(key, value))


def set_email_imap_password(
    account_id: str,
    password: str,
    username: Optional[str] = None,
    user_scope_id: Optional[str] = None,
) -> None:
    """Store IMAP/SMTP password for an account. Prefer keyring; fallback to encrypted file. Optional username/user_scope_id for multi-user scope."""
    key = _credential_key(account_id, "imap", _cred_key_username(username), user_scope_id=_cred_key_scope(user_scope_id))
    value = json.dumps({"password": password, "type": "imap"})
    if keyring_available():
        try:
            import keyring
            keyring.set_password(SERVICE_NAME, key, value)
            return
        except Exception as e:
            logger.warning("Keyring set failed, using fallback: %s", e)
    _store().update(lambda d: d.__setitem__(key, value))


def delete_email_credentials(
    account_id: str,
    provider: Optional[str] = None,
    username: Optional[str] = None,
    user_scope_id: Optional[str] = None,
) -> None:
    """
    Remove stored credentials for an account.
    If provider is None, deletes both email:* and email:imap:* keys for this account_id.
    Optional username/user_scope_id for multi-user scope.
    """
    safe_username = _cred_key_username(username)
    safe_scope = _cred_key_scope(user_scope_id)
    
    # Collect all possible keys to delete (primary + legacy admin)
    base_keys = []
    if provider:
        base_keys.append((account_id, provider, safe_username, safe_scope))
        if safe_username is None: # Add legacy admin fallback for deletion
            base_keys.append((account_id, provider, "admin", safe_scope))
    else:
        # Every lane, or a deleted account leaves an orphaned token behind
        # (fail-closed lifecycle, EMAIL_CLIENT.md).
        for p in _EMAIL_PROVIDERS:
            base_keys.append((account_id, p, safe_username, safe_scope))
            if safe_username is None:
                base_keys.append((account_id, p, "admin", safe_scope))

    keys_to_delete = []
    for aid, p, u, s in base_keys:
        keys_to_delete.append(_credential_key(aid, p, u, user_scope_id=s))

    if keyring_available():
        try:
            import keyring
            for k in keys_to_delete:
                try:
                    keyring.delete_password(SERVICE_NAME, k)
                except Exception:
                    pass
            return
        except Exception as e:
            logger.warning("Keyring delete failed, cleaning fallback: %s", e)

    def _drop(d):
        for k in keys_to_delete:
            d.pop(k, None)
    _store().update(_drop)


# Every provider segment a mail credential is stored under. microsoft_imap is the token lane an
# OAuth Microsoft account gets after the IMAP re-consent (imap_client uses it for XOAUTH2).
_EMAIL_PROVIDERS = ("email", "imap", "gmail", "microsoft", "microsoft_imap", "outlook", "apple",
                    "icloud")
_CLOUD_PROVIDERS = ("google_drive", "onedrive", "dropbox", "icloud",
                    "nextcloud")


def _identity_prefix(identity: str, by_name: bool, key: str) -> str:
    """What `key` starts with when it is this identity's, "" when its namespace has no such
    form. The inverse of `build_credential_key`; account ids can hold a colon, so the key is
    compared by its beginning and never split into segments."""
    namespace, _, rest = key.partition(":")
    if namespace not in _KEY_PROFILES or not identity:
        return ""
    has_provider, _admin_form, name_prefix = _KEY_PROFILES[namespace]
    head = [namespace] + ([rest.partition(":")[0]] if has_provider else [])
    if by_name:
        identity = identity.strip().lower().replace(" ", "_")
        head += [name_prefix] if name_prefix else []
    return ":".join([*head, identity, ""])


class CredentialsLeft(RuntimeError):
    """Credentials of an ended account that could not be removed. ``spaces`` are the namespaces
    ("email", "cloud", "github") whose connection lists are still needed to find them; ``file``
    is the store that cannot be read, when that is the reason; ``silent`` are the namespaces
    whose keyring does not answer and may hold some."""

    def __init__(self, reason: str, spaces: Set[str], file: str = "",
                 silent: FrozenSet[str] = frozenset()):
        super().__init__(reason)
        self.spaces = spaces
        self.file = file
        self.silent = silent


def forget_identity(user_scope_id: str, username: str,
                    connected: Set[Tuple[str, FrozenSet[str]]], *,
                    keep: List[Tuple[str, str]],
                    in_files: Optional[Dict[str, List[str]]] = None,
                    note: Callable[[Dict[str, List[str]]], None] = lambda _keys: None) -> None:
    """Remove every credential stored for one account that ends (`vaf.core.account_end`): the
    keys with its scope and, when `username` is not empty, the older ones with its name.
    ``connected`` are its connections, as (namespace, the ids of one): an encrypted store can be
    searched, an operating system's keyring only be asked for a key. ``keep`` are the accounts
    that stand, as (scope, name): a key that is as much one of theirs stays.

    A run can end between the keys and the lists that name them, and the next one must be able
    to tell a connection whose key this removed from one whose key was never in a file. So
    ``note`` gets every key found in a file, per namespace, before the first is removed (what it
    raises, this raises, with nothing removed), and ``in_files`` is what an earlier run noted.

    Raises `CredentialsLeft` when a store cannot be read, a keyring entry is still there
    afterwards, or no keyring answers and one may hold the key of a listed connection: its key
    was in no file, or this installation has had a keyring (`secure_store.keyring_was_used`),
    where an older key can lie beside the one in the file. What could be removed is removed
    either way."""
    from vaf.cloud import credential_cloud
    from vaf.core import user_secrets
    from vaf.github import credential_github

    def owned_by(scope: str, name: str, key: str) -> int:
        """The length of the identity part that matches, 0 for none."""
        return max(len(p) for p in (_identity_prefix(scope, False, key),
                                    _identity_prefix(name, True, key), "") if key.startswith(p))

    def ends(key: str) -> bool:
        mine = owned_by(user_scope_id, username, key)
        return bool(mine) and all(owned_by(s, n, key) < mine for s, n in keep)

    errors: List[CredentialsLeft] = []
    found: Dict[str, List[str]] = {}

    def unreadable(space: str, path: Path, e: BaseException) -> None:
        # With the file's name: creating an account waits until somebody looks at that file.
        reason = describe_error(e) or "it cannot be decrypted"
        errors.append(CredentialsLeft(f"{path.name}: {reason}", {space}, path.name))

    def forget_in(store: SecureBlobStore) -> Callable[[List[str]], Any]:
        return lambda keys: store.update(lambda d: [d.pop(k, None) for k in keys], strict=True)

    # Per namespace: the file, how to find the keys in it, how to drop them.
    files: Dict[str, Tuple[Path, Callable[[], List[str]], Callable[[List[str]], Any]]] = {
        space: (store.enc_path, lambda s=store: [k for k in s.load_strict() if ends(k)],
                forget_in(store))
        for space, store in (("email", _store()), ("cloud", credential_cloud._store()),
                             ("secret", user_secrets._store()))}
    files["github"] = (credential_github._get_fallback_path(),
                       lambda: credential_github.keys_in_file(ends), credential_github.forget_keys)
    for space, (path, find, _drop) in files.items():
        try:
            found[space] = find()
        except Exception as e:                                            # noqa: BLE001
            unreadable(space, path, e)
    if any(found.values()):
        note({space: keys for space, keys in found.items() if keys})
    for space, keys in found.items():
        path, _find, drop = files[space]
        try:
            if keys:
                drop(keys)
        except Exception as e:                                            # noqa: BLE001
            unreadable(space, path, e)

    for space, service, providers, answers in (
            ("email", SERVICE_NAME, _EMAIL_PROVIDERS, keyring_available),
            ("cloud", credential_cloud.SERVICE_NAME, _CLOUD_PROVIDERS,
             credential_cloud.keyring_available),
            ("github", credential_github.SERVICE_NAME, (None,),
             credential_github._keyring_available)):
        listed = []                 # per connection: its ids as they are spelled, its keys
        for of, ids in connected:
            if of == space:
                spelled = {s for i in ids for s in credential_cloud._normalize_google_email(i)}
                listed.append((spelled, {
                    key for account_id in spelled for provider in providers
                    for who in ({"user_scope_id": user_scope_id}, {"username": username})
                    if any(who.values()) and ends(key := build_credential_key(
                        account_id, namespace=space, provider=provider, **who))}))
        # What an earlier run noted is tried again as well: with `ends`, because an account of
        # this name may stand by now.
        filed = {*found.get(space, ()), *(k for k in (in_files or {}).get(space, ()) if ends(k))}
        if answers():
            import keyring
            for key in sorted(filed.union(*(keys for _ids, keys in listed))):
                try:
                    if keyring.get_password(service, key) is not None:
                        keyring.delete_password(service, key)
                except Exception as e:                                    # noqa: BLE001
                    errors.append(CredentialsLeft(describe_error(e), {space}))
        elif space in found and any(
                keys and (keyring_was_used()
                          or not any(k.endswith(f":{i}") for k in filed for i in spelled))
                for spelled, keys in listed):
            errors.append(CredentialsLeft(
                "the keyring of this system does not answer, and it may hold them", {space},
                silent=frozenset({space})))
    if errors:
        raise CredentialsLeft(str(errors[0]), set().union(*(e.spaces for e in errors)),
                              next((e.file for e in errors if e.file), ""),
                              frozenset().union(*(e.silent for e in errors)))


def _mask(s: str) -> str:
    """Mask credential key for logging (show only prefix)."""
    if len(s) <= 12:
        return "***"
    return s[:8] + "***"


def is_keyring_used() -> bool:
    """Return True if keyring backend is in use (for UI hint)."""
    return keyring_available()
