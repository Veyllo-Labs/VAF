# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Which tools and workflows a user's account may use - resolved per turn/run.

THE GAP THIS CLOSES. The admin's per-user tool selection has been stored
(`LocalUser.permissions["tools"]`), shown in the UI and enforced by NOTHING: the JWT never
carried it, and the only readers in the whole repository were the admin routes mirroring it
back for display. An admin could untick the coder for a user and that user's chat still
received the full registry. The UI has said so honestly since a19; this module is what makes
the checkbox true. The workflow half (`permissions["workflows"]`, saved-template ids,
consumed by the engine's start gate) had the identical history and gets the identical
resolution: same store, same semantics, same cache, same invalidation.

SEMANTICS, pinned by tests because each choice has a failure mode on the other side:

- The stored list is an ALLOWLIST - the tools the user MAY use. That is what the admin UI
  builds (its presets expand to lists of permitted tool names).
- No ACTIVE account with this scope (deleted, deactivated, never existed) -> NOTHING.
  It used to be the opposite: a missing row read as "no restriction", so a deleted account
  whose token or running turn was still alive was handed every tool, and deactivating an
  account - documented as THE lever to block everything - did not touch its tools at all.
  The machine owner is not affected: the local-admin scope is an admin identity and never
  consults this list, with or without a row.
- An active account with no `permissions` dict, no `"tools"` key, or an EMPTY list ->
  UNRESTRICTED. Empty must mean unrestricted because `[]` is the API model's creation
  default - a user created through the route without the picker would otherwise be locked
  out of every tool.
- The reserved entry `NOTHING_ALLOWED` ("!none") alone -> NOTHING. It is how the user manager
  stores "nothing ticked", which `[]` cannot say. Names next to it win. Any other value that
  is not a list of names -> NOTHING: it was meant as a limit, and nobody can read which.
- Admins are never restricted (same `is_admin_identity` rule as every other gate).
- The store cannot be asked -> `PermissionsUnreadable`, which every gate reads as a refusal.
  Not "no restriction": what an admin took away holds during an outage too. The machine owner
  and administrators are exempt before this module is asked, so their work goes on.

RESOLUTION IS PER TURN, NOT PER LOGIN, deliberately: a revocation has to take effect
immediately, not after the next token refresh. The auth DB is async (asyncpg) while the
dispatch path is sync worker-thread code, so the lookup runs its own loop; a short TTL
cache keeps it to one connect per burst and bounds revocation latency to seconds. Called on
a running event loop, the lookup goes to a side thread and the caller waits for it
(`_ask_store`), so a caller on the loop should be on a thread of its own.
"""
import asyncio
import errno
import threading
import time
import uuid
from typing import Optional

from vaf.core.outage import OutageMemory

_TTL_SECONDS = 10.0
# What the row lookup answers when no ACTIVE account has the scope: nothing is allowed.
_NO_ACCOUNT = object()
_cache: dict = {}          # tools:     scope -> (monotonic_ts, frozenset | None)
_wf_cache: dict = {}       # workflows: scope -> (monotonic_ts, frozenset | None)
_cache_lock = threading.Lock()


# How long an auth store that could not be reached counts as unreachable before it is
# asked again. Deliberate: the directory and the permission row are read on hot paths
# (every send to a Veyllo App device asks whether its account still stands, every tool
# call asks the account's allowlist), and on Windows a connect to a closed
# local port is refused only after about two seconds of SYN retries, not at once as on
# Linux; measured on the Windows CI, the app-link test files took 20 to 150 minutes there
# and seconds elsewhere. Answering "unreachable" again for this long changes no answer -
# each caller gets exactly what an unreachable store gives it - it only delays noticing
# that the store is back by at most this long.
_STORE_DOWN_S = 30.0
_store_down = OutageMemory(_STORE_DOWN_S)   # keyed on the database url
# How long a lookup called on a running event loop waits for its side thread (`_ask_store`).
_DIRECTORY_JOIN_S = 5.0
# The one reserved entry of a stored tool or workflow list: nothing is allowed. A list that
# names a tool nobody has reads the same way in a version that does not know the entry.
NOTHING_ALLOWED = "!none"


class PermissionsUnreadable(RuntimeError):
    """What an account may use could not be asked. A gate that hears this refuses."""

    def __init__(self) -> None:
        super().__init__("what this account may use could not be read just now")


def _store_url() -> str:
    try:
        from vaf.memory.database import get_database_url
        return str(get_database_url() or "")
    except Exception:
        return ""


def _ask_store(make_coro):
    """Run one lookup against the auth store from sync code and return its answer. Raises
    when the store could not be asked.

    With no event loop running the lookup gets a loop of its own; on a running one it goes to
    a side thread, and the caller waits up to ``_DIRECTORY_JOIN_S`` for it. A store that
    failed is not asked again for ``_STORE_DOWN_S`` seconds (per database url). A side thread
    still waiting raises `TimeoutError` and does NOT count as an outage: a slow store was
    reached, and remembering it as unreachable would refuse every account for the whole
    pause. Named boundary: a store that neither answers nor refuses costs every such call the
    full wait, which is one more reason for a caller on the loop to use a thread."""
    url = _store_url()
    if _store_down.is_down(url):
        raise ConnectionError("auth store unreachable (asked again after a pause)")
    asked = _store_down.mark()
    try:
        asyncio.get_running_loop()
        running = True
    except RuntimeError:
        running = False
    outcome: dict = {}

    def _run() -> None:
        try:
            outcome["answer"] = asyncio.run(make_coro())
        except Exception as exc:                                # noqa: BLE001 - raised below
            outcome["error"] = exc

    if running:
        worker = threading.Thread(target=_run, daemon=True, name="AuthStoreLookup")
        worker.start()
        worker.join(timeout=_DIRECTORY_JOIN_S)
        if worker.is_alive():
            raise TimeoutError("the auth store did not answer in time")
    else:
        _run()
    if "answer" not in outcome:
        _store_down.failed(url, asked)
        raise outcome.get("error") or RuntimeError("the auth store lookup ended without an answer")
    _store_down.reached(url)
    return outcome["answer"]


def _fetch_permissions_row(user_scope_id: str):
    """One DB read: the permissions dict of the ACTIVE account with this scope, or
    `_NO_ACCOUNT` when there is none (deleted, deactivated, never existed). An unreachable
    DB raises; the caller decides what that means."""
    try:
        scope = uuid.UUID(str(user_scope_id))
    except ValueError:
        # The column holds UUIDs: no account can have this scope. Asked, the store answers
        # with an error, which would count as an outage and refuse every other account.
        return _NO_ACCOUNT

    from sqlalchemy import select

    from vaf.auth.database import get_auth_db
    from vaf.auth.models import LocalUser

    async def _query():
        from vaf.auth import account_seal
        async with get_auth_db() as session:
            result = await session.execute(
                select(LocalUser).where(LocalUser.user_scope_id == scope)
            )
            user = result.scalar_one_or_none()
            if user is None or not user.is_active:
                return _NO_ACCOUNT
            # Permissions edited in the database alone (an empty list is unrestricted) grant
            # nothing: a row whose seal does not verify is no account.
            if not account_seal.check(user, where="permissions"):
                return _NO_ACCOUNT
            return user.permissions

    return _ask_store(_query)


def _lookup_allowed_tools(user_scope_id: str) -> Optional[frozenset]:
    """One DB read. Returns None for unrestricted, a frozenset for an allowlist."""
    return _tools_from_permissions(_fetch_permissions_row(user_scope_id))


def _lookup_confirmation_bypass(user_scope_id: str) -> bool:
    """True only when the admin explicitly granted this user the hands-off switch.

    Absence, a missing row, a malformed dict - everything that is not a literal
    True - is False. An unreachable DB must widen nothing here, because this
    flag does not restrict a user, it removes a question the machine owner
    normally gets to answer.
    """
    perms = _fetch_permissions_row(user_scope_id)
    return bool(isinstance(perms, dict) and perms.get("confirmation_bypass") is True)


def _lookup_allowed_workflows(user_scope_id: str) -> Optional[frozenset]:
    """The workflow twin of _lookup_allowed_tools; same read, other key."""
    return _workflows_from_permissions(_fetch_permissions_row(user_scope_id))


def _entries_from_permissions(perms, key: str) -> Optional[frozenset]:
    """The pinned semantics as a pure function, so tests hold the rules without a DB.

    Identical for tools and workflows: no active account means NOTHING. For an active one no
    permissions, no key, None and the EMPTY list mean UNRESTRICTED - `[]` is the API model's
    creation default for BOTH keys, and a user created without the picker must not be locked
    out of everything. A list of names allows those names. Everything else - the
    `NOTHING_ALLOWED` entry alone, a value that is no list, a list without a name - allows
    nothing: it was stored as a limit and cannot be read as the absence of one.
    """
    if perms is _NO_ACCOUNT:
        return frozenset()          # no active account: nothing, not everything
    if perms is None:
        return None
    if not isinstance(perms, dict):
        return frozenset()
    entries = perms.get(key)
    if entries is None or entries == []:
        return None
    if not isinstance(entries, list):
        return frozenset()
    return frozenset(e for e in entries
                     if isinstance(e, str) and e.strip() and e.strip() != NOTHING_ALLOWED)


def _tools_from_permissions(perms) -> Optional[frozenset]:
    return _entries_from_permissions(perms, "tools")


def _workflows_from_permissions(perms) -> Optional[frozenset]:
    return _entries_from_permissions(perms, "workflows")


def same_list(key: str, one, other) -> bool:
    """Whether two stored permissions allow the same under ``key`` (``tools`` or ``workflows``),
    whatever the order; a missing and an empty list both mean no limit."""
    return _entries_from_permissions(one, key) == _entries_from_permissions(other, key)


def _resolve_cached(scope: str, cache: dict, lookup) -> Optional[frozenset]:
    """TTL-cached resolution shared by both allowlists and the hands-off switch.

    Raises `PermissionsUnreadable` when the store could not be asked, and caches nothing then:
    the first question after the store is back gets the real answer. An answer inside its TTL
    still counts, an older one does not. Deliberate: a kept answer would need a limit of its
    own, and the store is asked again after `_STORE_DOWN_S` at the latest.
    """
    now = time.monotonic()
    with _cache_lock:
        hit = cache.get(scope)
        if hit and now - hit[0] < _TTL_SECONDS:
            return hit[1]

    try:
        allowed = lookup(scope)
    except Exception as exc:
        raise PermissionsUnreadable() from exc
    with _cache_lock:
        cache[scope] = (now, allowed)
        if len(cache) > 256:
            cutoff = now - _TTL_SECONDS
            for key in [k for k, v in cache.items() if v[0] < cutoff]:
                cache.pop(key, None)
    return allowed


def resolve_allowed_tools(user_scope_id: Optional[str]) -> Optional[frozenset]:
    """The funnel's question: which tools may this scope use? None = unrestricted.

    Raises `PermissionsUnreadable` when that cannot be read; the funnel refuses then.
    """
    scope = str(user_scope_id or "").strip()
    if not scope:
        return None
    return _resolve_cached(scope, _cache, _lookup_allowed_tools)


def resolve_allowed_workflows(user_scope_id: Optional[str]) -> Optional[frozenset]:
    """The start gate's question: which saved workflow templates may this scope start?

    None = unrestricted. Raises `PermissionsUnreadable` like `resolve_allowed_tools`.
    """
    scope = str(user_scope_id or "").strip()
    if not scope:
        return None
    return _resolve_cached(scope, _wf_cache, _lookup_allowed_workflows)


_bypass_cache: dict = {}


def resolve_confirmation_bypass(user_scope_id: Optional[str]) -> bool:
    """The gate's question: did the admin grant this scope the hands-off switch?

    False for no scope, False when nothing is known (fail-closed; see the
    lookup's docstring), cached like the allowlists and invalidated with them.
    Never raises.
    """
    scope = str(user_scope_id or "").strip()
    if not scope:
        return False
    try:
        return _resolve_cached(scope, _bypass_cache, _lookup_confirmation_bypass) is True
    except PermissionsUnreadable:
        return False


def list_accounts() -> list:
    """The account directory resolver the harness registers (`set_account_directory_resolver`).

    Every account in the auth store as ``{"username", "user_scope_id", "active", "role"}``,
    names as stored. Never raises: an unreachable store is an empty directory, which
    for what is built on it - finding somebody to invite, resolving the account a messenger
    number is registered for - is the safe answer.
    Runs the async store from a sync caller through `_ask_store`, like the permission lookups:
    on a running event loop (a WebSocket handler) the lookup goes to a side thread, so callers
    on the loop should hand this to an executor. A store that could not be reached is not
    asked again for ``_STORE_DOWN_S`` seconds, and a store that did not answer in time answers
    the same empty directory without counting as an outage.
    """
    async def _lookup() -> list:
        from sqlalchemy import select
        from vaf.auth.database import get_auth_db
        from vaf.auth.models import LocalUser
        from vaf.auth import account_seal
        async with get_auth_db() as db:
            users = (await db.execute(select(LocalUser))).scalars().all()
        # A row changed outside VAF lists as inactive: the directory answers who is an admin.
        return [{"username": str(u.username), "user_scope_id": str(u.user_scope_id),
                 "active": bool(u.is_active) and account_seal.is_sealed(u),
                 "role": str(u.role or "")}
                for u in users if u.username and u.user_scope_id]

    try:
        return list(_ask_store(_lookup) or [])
    except Exception:
        from vaf.core.tool_dispatch import UnreadAccounts
        return UnreadAccounts()


_standing_cache: dict = {}   # scope -> (monotonic_ts, (standing, role))


# The same for the two questions every request and every socket asks (`account_standing_async`,
# `sessions.session_standing_async`), but no longer than their own answers are kept: their
# "unknown" lets a token stand, so the pause must not outlast what a cached "active" may.
_standing_down = OutageMemory(_TTL_SECONDS)


def standing_store_is_down() -> bool:
    return _standing_down.is_down(_store_url())


# A process that has none of these left cannot dial, which says nothing about the store.
# Windows sockets have a number of their own for the first.
_LOCAL_SHORTAGE = {errno.EMFILE, errno.ENFILE, errno.ENOBUFS, errno.ENOMEM,
                   getattr(errno, "WSAEMFILE", errno.EMFILE)}


def standing_mark() -> int:
    """Taken before the store is asked, for `note_standing_failure`."""
    return _standing_down.mark()


def note_standing_failure(exc: BaseException, asked: int) -> None:
    """Remember a store that could not be reached. One that was slow or answered with an error,
    and a shortage in this process, are no outage: the next question asks again. An OSError
    without a number counts, because that is how two refused addresses of "localhost" arrive."""
    if (isinstance(exc, OSError) and not isinstance(exc, TimeoutError)
            and exc.errno not in _LOCAL_SHORTAGE):
        _standing_down.failed(_store_url(), asked)


async def account_standing_async(user_scope_id: Optional[str]) -> tuple:
    """Whether the account behind a token still stands, for the request path (async).

    Returns ``(standing, role)``: "active" with the role stored now, "inactive", "missing"
    (deleted, or never existed), or "unknown" when the store cannot be asked. Such a sign-in
    stands (`token_still_stands`): refusing it would sign every device out at each restart of
    the database. What the account may USE is refused meanwhile (`PermissionsUnreadable`).
    Cached for the same few seconds as the allowlists and cleared with them, so a
    deactivation reaches the next request at once. Never raises."""
    scope = str(user_scope_id or "").strip()
    if not scope:
        return ("unknown", "")
    now = time.monotonic()
    with _cache_lock:
        hit = _standing_cache.get(scope)
        if hit and now - hit[0] < _TTL_SECONDS:
            return hit[1]
    if standing_store_is_down():
        return ("unknown", "")
    asked = standing_mark()
    try:
        from sqlalchemy import select

        from vaf.auth.database import get_auth_db
        from vaf.auth.models import LocalUser
        from vaf.auth import account_seal
        async with get_auth_db() as session:
            user = (await session.execute(
                select(LocalUser).where(LocalUser.user_scope_id == scope))).scalar_one_or_none()
        if user is None:
            answer = ("missing", "")
        elif not account_seal.check(user, where="account standing"):
            # Changed outside VAF: the token that names it no longer stands.
            answer = ("tampered", "")
        else:
            answer = ("active" if user.is_active else "inactive", str(user.role or "").strip().lower())
    except Exception as exc:
        note_standing_failure(exc, asked)
        return ("unknown", "")
    with _cache_lock:
        _standing_cache[scope] = (now, answer)
        if len(_standing_cache) > 256:
            cutoff = now - _TTL_SECONDS
            for key in [k for k, v in _standing_cache.items() if v[0] < cutoff]:
                _standing_cache.pop(key, None)
    return answer


def token_still_stands(standing: tuple, token_role: Optional[str]) -> bool:
    """A valid signature is not enough: the account must still exist, be active and hold
    the role the token was issued with (a demoted admin's token would keep admin rights for
    its whole lifetime otherwise). An unreachable store keeps the token (`account_standing_async`)."""
    state, role = standing
    if state == "unknown":
        return True
    if state != "active":
        return False
    return not role or role == str(token_role or "").strip().lower()


def invalidate_permissions_cache(user_scope_id: Optional[str] = None) -> None:
    """Called by the admin update route so a revocation beats the TTL. Clears BOTH
    allowlists: the route writes tools and workflows in one save. It also forgets a
    remembered store outage: whoever just saved reached the store, so the next lookup asks
    it at once instead of answering from the outage. A lookup that is still waiting and fails
    afterwards does not bring the outage back (`OutageMemory.mark`)."""
    _store_down.forget()
    _standing_down.forget()
    with _cache_lock:
        if user_scope_id is None:
            _cache.clear()
            _wf_cache.clear()
            _bypass_cache.clear()
            _standing_cache.clear()
        else:
            _cache.pop(str(user_scope_id).strip(), None)
            _wf_cache.pop(str(user_scope_id).strip(), None)
            _bypass_cache.pop(str(user_scope_id).strip(), None)
            _standing_cache.pop(str(user_scope_id).strip(), None)
