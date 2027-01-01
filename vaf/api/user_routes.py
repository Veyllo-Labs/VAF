# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
User Management API routes for Local Network Admin panel.

Endpoints:
- GET  /api/users         - List all users (Admin only)
- POST /api/users         - Create new user (Admin only)
- GET  /api/users/{id}    - Get user details (Admin only)
- PUT  /api/users/{id}    - Update user (Admin only)
- DELETE /api/users/{id}  - Delete user, keeping or deleting its data (Admin only)
- GET  /api/users/ended   - Deleted accounts whose data is kept (Admin only)
- DELETE /api/users/ended/{id} - Delete that data for good (Admin only)
- POST /api/users/ended/retry - Finish what was left of deletions (Admin only)
- POST /api/users/ended/forget-connection - Drop a deleted account's connection entry (Admin only)
- POST /api/users/{id}/sign-out - End every session of the user and close its sockets (Admin only)
"""

import logging
import secrets
import uuid as uuid_module
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, status, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vaf import describe_error
from vaf.auth.models import LocalUser, UserRole, utc_now_naive
from vaf.auth.database import get_auth_db
from vaf.auth.crypto import hash_password_async
from vaf.auth import account_seal, owner_password, sign_in_state, user_admin
from vaf.auth import permissions as permission_rules
from vaf.auth.caller import UNLINKED_SIGN_IN, caller_is_admin, request_account  # noqa: F401
from vaf.auth.user_admin import count_other_active_admins, refuse_dangerous_user_change
from vaf.core.config import get_local_admin_scope_id, is_admin_identity

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/users", tags=["users"])


def require_admin(request: Request) -> Dict[str, Any]:
    """Dependency: the caller's account (`request_account`), which must have admin rights by the
    rule of `caller_is_admin`."""
    user = request_account(request)
    if not is_admin_identity(user["role"], user["user_scope_id"]):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an admin can do this.",
        )
    return user


# --- Request/Response Models ---

def _refuse_unsealed(user, where: str) -> None:
    """An admin edit of a row changed outside VAF would re-seal whatever was put there:
    refused (409); deleting the account stays possible, and the terminal can reset it."""
    if not account_seal.check(user, where=where):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=account_seal.REFUSAL_EDIT)


def caller_identity(caller: dict) -> tuple:
    """The (id, scope) of whoever is making the request, from `request_account`'s answer.

    The key is ``user_id``: the middleware maps the JWT ``sub`` claim onto that name
    (vaf/auth/middleware.py). Reading ``sub`` here yields None on every request and
    silently disables the id half of the self-check - it did, until a review measured it.
    The tokenless local-admin caller has no id at all, which is why the scope is the
    second half rather than a nicety.
    """
    caller = caller or {}
    return caller.get("user_id") or caller.get("sub"), caller.get("user_scope_id")


class UserCreate(BaseModel):
    username: str
    email: Optional[str] = None
    password: Optional[str] = None  # Auto-generated if not provided
    role: str = "user"
    tools: List[str] = []
    workflows: List[str] = []
    create_db: bool = True  # Whether to enable memory for this user


class UserUpdate(BaseModel):
    email: Optional[str] = None
    role: Optional[str] = None
    tools: Optional[List[str]] = None
    workflows: Optional[List[str]] = None
    # The lists this change was made from. When another one is stored by now the answer is 409 and
    # nothing is changed, so nobody gets back what somebody else just took away. Absent: no check.
    expected_tools: Optional[List[str]] = None
    expected_workflows: Optional[List[str]] = None
    is_active: Optional[bool] = None
    # The hands-off switch: the agent skips the tool-confirmation dialog for this
    # user. Admin-granted (this route is require_admin), announced per use via
    # gate_bypassed events, default absent = off.
    confirmation_bypass: Optional[bool] = None


class UserResponse(BaseModel):
    id: str
    username: str
    email: Optional[str] = None
    role: str
    is_active: bool
    requires_2fa_setup: bool
    tools: List[str] = []
    workflows: List[str] = []
    created_at: str
    last_login: Optional[str] = None

    class Config:
        from_attributes = True


class ResetRequest(BaseModel):
    """What may go with a reset or a sign-out everywhere. Without a body the account's paired Veyllo
    Apps stay connected, as they always did."""
    disconnect_apps: bool = False


async def _apps_gone(data: Optional[ResetRequest], user, admin: Dict[str, Any], reason: str) -> Optional[int]:
    """`apps_disconnected` of an answer: how many of the account's Veyllo Apps were disconnected, 0
    when that was not asked for, None when it failed (they are still connected)."""
    if data is None or not data.disconnect_apps:
        return 0
    from vaf.api.auth_routes import disconnect_apps
    return await disconnect_apps(str(user.user_scope_id or ""), by=str(admin.get("username") or ""),
                                 reason=reason)


async def _paired_apps():
    """scope -> how many Veyllo Apps that account has paired; None for everybody when the list of
    devices cannot be read just now."""
    import asyncio
    from vaf.core.app_link import devices
    counts = await asyncio.to_thread(devices.count_by_account)
    return lambda scope: None if counts is None else counts.get(str(scope or "").strip(), 0)


# --- Endpoints ---

@router.get("/tool-universe")
async def tool_universe(_: dict = Depends(require_admin)):
    """Every tool name the per-user picker may govern beyond the main registry.

    The picker builds its list from the live registry, and several of the coder's inner
    tools - bash above all - are deliberately NOT in that registry (others, such as the git
    tools, are in both). Without this, "disable bash for this user" is not expressible: the
    allowlist could never contain or omit a name the admin was never shown. `coder_only`
    names come from the coder module's own declaration, so the picker cannot drift from
    what the child actually runs.

    A failure is a 503, never an empty list: the picker would take an empty list as loaded
    and save a preset without the coder's tools.
    """
    try:
        from vaf.tools.coder import CODER_ONLY_TOOL_NAMES
        return {"coder_only": sorted(CODER_ONLY_TOOL_NAMES)}
    except Exception as exc:
        logger.warning("tool-universe: the coder's tool names could not be read: %s", exc)
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="The coding agent's tool list is not available.") from exc


@router.get("")
async def list_users(_: Dict[str, Any] = Depends(require_admin)):
    """List all users (admin only). Returns empty list if DB not available."""
    try:
        # REAL online status: a user is "online" if one of their scopes currently has a live WebSocket
        # connection (the connection manager tracks the user_scope_id per socket). This is the actual
        # activity — NOT the is_active account flag, and NOT last_login (which is null for a localhost-
        # trust session that never went through password login).
        online_scopes = set()
        try:
            from vaf.harness.web_server import manager as _wsmgr
            for _conn in list(getattr(_wsmgr, "active_connections", []) or []):
                try:
                    _sc = _wsmgr.get_connection_user(_conn)
                    if _sc:
                        online_scopes.add(str(_sc))
                except Exception:
                    pass
        except Exception:
            pass
        admin_scope = str(get_local_admin_scope_id())
        can_be_deleted = user_admin.data_can_be_deleted()
        paired_apps = await _paired_apps()

        def _is_online(u) -> bool:
            uscope = str(u.user_scope_id) if u.user_scope_id else ""
            # The local admin connects under the configured admin scope, which may differ from this row's
            # user_scope_id — so treat any admin as online when the admin scope is connected.
            is_admin = (u.role == UserRole.ADMIN) or (bool(uscope) and uscope == admin_scope)
            return (bool(uscope) and uscope in online_scopes) or (is_admin and admin_scope in online_scopes)

        async with get_auth_db() as db:
            result = await db.execute(select(LocalUser).order_by(LocalUser.created_at.desc()))
            users = result.scalars().all()

            return [
                {
                    "id": str(user.id),
                    "username": user.username,
                    "email": user.permissions.get("email") if user.permissions else None,
                    "role": user.role,
                    "is_active": user.is_active,
                    "online": _is_online(user),
                    "requires_2fa_setup": user.requires_2fa_setup,
                    # An administrator set the password; the person replaces it at the next sign-in.
                    "must_change_password": sign_in_state.must_change(user),
                    # Whether DELETE with data=delete is possible: never for the machine owner's.
                    "data_can_be_deleted": can_be_deleted(user.user_scope_id),
                    "sealed": account_seal.is_sealed(user),
                    # How many Veyllo Apps the account has paired; null while that cannot be read.
                    "paired_apps": paired_apps(user.user_scope_id),
                    "tools": user.permissions.get("tools", []) if user.permissions else [],
                    "workflows": user.permissions.get("workflows", []) if user.permissions else [],
                    "confirmation_bypass": bool(user.permissions.get("confirmation_bypass")) if user.permissions else False,
                    "created_at": user.created_at.isoformat() if user.created_at else None,
                    "last_login": user.last_login.isoformat() if user.last_login else None,
                }
                for user in users
            ]
    except Exception as e:
        logger.warning(f"Failed to list users: {e}")
        return []


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_user(data: UserCreate, admin: Dict[str, Any] = Depends(require_admin)):
    """Create a new user account (admin only). Whoever it is for replaces the password at the first
    sign-in, typed here or generated: the administrator knows it."""
    try:
        async with get_auth_db() as db:
            # Generate password if not provided
            password = data.password or secrets.token_urlsafe(12)

            # Same rules as the first admin gets - this route used to check
            # duplicates case-SENSITIVELY and to accept any password length,
            # so "Alice" and "alice" could both exist and an admin could hand
            # out a two-character password.
            from vaf.auth.user_admin import UserAdminError, create_local_user
            try:
                user = await create_local_user(
                    db,
                    username=data.username,
                    password=password,
                    role=data.role,
                    permissions={
                        "email": data.email,
                        "tools": data.tools,
                        "workflows": data.workflows,
                        "memory_enabled": data.create_db,
                    },
                    must_change_password=True,
                )
            except UserAdminError as e:
                # The code travels with the sentence, so the user editor can say a refused
                # password (`password_too_short`, `password_common`) in the admin's language.
                return _refusal(e)
            user_admin.log_permissions_change(str(user.username), None, user.permissions,
                                              str(admin.get("username") or "") or "an administrator",
                                              is_admin=is_admin_identity(user.role, user.user_scope_id))

            return {
                "id": str(user.id),
                "username": user.username,
                "temporary_password": password if not data.password else None,
                "message": "User created successfully"
            }

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to create user: %s", describe_error(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to create user: {describe_error(e)}"
        )


# Before `/{user_id}`, which would take "ended" for an id.
@router.get("/ended")
async def list_ended_accounts(_: Dict[str, Any] = Depends(require_admin)):
    """The deleted accounts whose data is kept, or whose end is not finished (admin only)."""
    try:
        return {"accounts": await user_admin.ended_accounts_view()}
    except user_admin.UserAdminError as e:
        return _refusal(e)


@router.post("/ended/retry")
async def retry_account_ends(_: Dict[str, Any] = Depends(require_admin)):
    """Try again to finish what is left of deleted accounts (admin only): what the start does.
    Kept data stays kept."""
    return await _to_its_end(user_admin.retry_account_ends, "finish the deletions")


class ForgetConnection(BaseModel):
    """One entry of a connection list, as ``entries`` of a refusal or of a ``left`` row names it."""
    entry: str


@router.post("/ended/forget-connection")
async def forget_connection(data: ForgetConnection, admin: Dict[str, Any] = Depends(require_admin)):
    """Remove a deleted account's entry from a connection list whose keyring never answers again
    (admin only)."""
    return await _to_its_end(lambda: user_admin.forget_connection(
        data.entry, by=str(admin.get("username") or "")), "remove the connection")


@router.delete("/ended/{entry_id}")
async def delete_ended_account(entry_id: str, name: Optional[str] = None,
                               admin: Dict[str, Any] = Depends(require_admin)):
    """Delete the kept data of a deleted account for good, or try again what was left (admin only).
    ``name`` is the user name the entry carries; without it nothing is deleted (400, code
    ``name_needed``)."""
    return await _to_its_end(lambda: user_admin.delete_kept_data(
        entry_id, name=name, by=str(admin.get("username") or "")), "delete the kept data")


@router.get("/{user_id}")
async def get_user(user_id: str, _: Dict[str, Any] = Depends(require_admin)):
    """Get a specific user by ID (admin only)."""
    try:
        async with get_auth_db() as db:
            result = await db.execute(
                select(LocalUser).where(LocalUser.id == uuid_module.UUID(user_id))
            )
            user = result.scalar_one_or_none()

            if not user:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="User not found"
                )

            return {
                "id": str(user.id),
                "username": user.username,
                "email": user.permissions.get("email") if user.permissions else None,
                "role": user.role,
                "is_active": user.is_active,
                "requires_2fa_setup": user.requires_2fa_setup,
                "must_change_password": sign_in_state.must_change(user),
                "paired_apps": (await _paired_apps())(user.user_scope_id),
                "tools": user.permissions.get("tools", []) if user.permissions else [],
                "workflows": user.permissions.get("workflows", []) if user.permissions else [],
                "confirmation_bypass": bool(user.permissions.get("confirmation_bypass")) if user.permissions else False,
                "created_at": user.created_at.isoformat() if user.created_at else None,
                "last_login": user.last_login.isoformat() if user.last_login else None,
            }

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to get user: %s", describe_error(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to get user: {describe_error(e)}"
        )


def _narrowed(before, after) -> bool:
    """Whether an allowlist change TAKES something away. Empty means unrestricted, so a list
    replacing nothing narrows, and an empty list replacing one widens."""
    old, new = set(before or []), set(after or [])
    if not new:
        return False
    if not old:
        return True
    return bool(old - new)


async def _apply_access_change(scope: str, *, revoke: bool = False, restore: bool = False,
                               stop: bool = False) -> None:
    """After the commit: clear the permission cache (before it, a lookup could re-cache the
    old answer for the cache's lifetime) and make the change reach work already running
    (vaf.core.revocation). The stopping kills processes, so it runs off the event loop."""
    try:
        from vaf.auth.permissions import invalidate_permissions_cache
        invalidate_permissions_cache(scope)
    except Exception:
        pass
    try:
        import asyncio
        from vaf import restore_account, revoke_account, stop_account_work
        if revoke:
            await asyncio.to_thread(revoke_account, scope)
        elif restore:
            restore_account(scope)
        elif stop:
            await asyncio.to_thread(stop_account_work, scope)
    except Exception as e:
        logger.warning(f"Applying an access change to running work failed: {e}")


@router.put("/{user_id}")
async def update_user(user_id: str, data: UserUpdate, admin: Dict[str, Any] = Depends(require_admin)):
    """Update a user's details (admin only)."""
    try:
        async with get_auth_db() as db:
            wanted = uuid_module.UUID(user_id)
            user = await (user_admin.row_and_admins_for_update(db, wanted)
                          if data.role is not None or data.is_active is not None
                          else account_seal.row_for_update(db, LocalUser.id == wanted))

            if not user:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="User not found"
                )
            _refuse_unsealed(user, "/api/users update")

            if data.role is not None or data.is_active is not None:
                caller_id, caller_scope = caller_identity(admin)
                reason = refuse_dangerous_user_change(
                    caller_id=caller_id,
                    caller_scope=caller_scope,
                    target_id=user.id,
                    target_scope=user.user_scope_id,
                    target_role=user.role,
                    target_active=user.is_active,
                    new_role=data.role,
                    new_is_active=data.is_active,
                    other_active_admins=await count_other_active_admins(db, user.id),
                )
                if reason:
                    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=reason)

            for key, expected in (("tools", data.expected_tools), ("workflows", data.expected_workflows)):
                if expected is not None and not permission_rules.same_list(
                        key, {key: expected}, user.permissions):
                    raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                                        detail=user_admin.LIST_CHANGED_MEANWHILE)

            # What the change takes away decides what happens to work already running.
            old_permissions = dict(user.permissions or {})
            was_active = bool(user.is_active)
            was_admin = is_admin_identity(user.role, user.user_scope_id)
            is_admin = (was_admin if data.role is None
                        else is_admin_identity(data.role, user.user_scope_id))
            demoted = was_admin and not is_admin

            # Update fields
            if data.role is not None:
                user.role = data.role.lower()
            if data.is_active is not None:
                user.is_active = data.is_active

            # Update permissions. A copy, never the loaded dict: the account seal reads the OLD
            # value from attribute history, so a dict changed in place looks changed outside VAF.
            permissions = dict(user.permissions or {})
            if data.email is not None:
                permissions["email"] = data.email
            if data.tools is not None:
                permissions["tools"] = data.tools
            if data.workflows is not None:
                permissions["workflows"] = data.workflows
            if data.confirmation_bypass is not None:
                permissions["confirmation_bypass"] = bool(data.confirmation_bypass)
            user.permissions = permissions
            user.updated_at = utc_now_naive()
            scope, name = str(user.user_scope_id), str(user.username or "")
            narrowed = (
                (data.tools is not None and _narrowed(old_permissions.get("tools"), data.tools))
                or (data.workflows is not None
                    and _narrowed(old_permissions.get("workflows"), data.workflows))
                or (data.confirmation_bypass is False and old_permissions.get("confirmation_bypass") is True)
            )

            await db.commit()
            user_admin.log_permissions_change(name, old_permissions, permissions,
                                              str(admin.get("username") or "") or "an administrator",
                                              was_admin=was_admin, is_admin=is_admin)
            if data.is_active is False and was_active:
                # A deactivated account's tokens end with it; a reactivation revives none.
                from vaf.auth.sessions import end_account_sessions
                await end_account_sessions(db, user.id)

            # A revocation must beat the resolver's TTL and reach what already runs.
            await _apply_access_change(
                scope,
                revoke=(data.is_active is False and was_active),
                restore=(data.is_active is True and not was_active),
                stop=bool(demoted or narrowed),
            )

            return {"message": "User updated successfully"}

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to update user: %s", describe_error(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to update user: {describe_error(e)}"
        )


async def _end_every_session(db, user) -> None:
    """After an admin reset the account's password or second factor: every session of it
    ends and its open sockets close. A reset happens because the old password or phone is no
    longer trusted, so nothing signed in with it may stay (measured before: the old token
    still answered 200)."""
    from vaf.api.auth_routes import close_account_sockets
    from vaf.auth.sessions import end_account_sessions
    await end_account_sessions(db, user.id)
    close_account_sockets(str(user.user_scope_id or ""))


@router.post("/{user_id}/sign-out")
async def sign_out_everywhere(user_id: str, data: Optional[ResetRequest] = None,
                              admin: Dict[str, Any] = Depends(require_admin)):
    """Sign an account out everywhere (admin only): every session of it ends and its open
    sockets close. `vaf users reset-password` asks this of the running service after it ended
    the sessions in the database itself: only the service holds the sockets, and a socket is
    checked only at its handshake, so an intruder's open chat stayed until a restart. With
    `disconnect_apps` the account's paired Veyllo Apps go too."""
    try:
        wanted = uuid_module.UUID(user_id)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    async with get_auth_db() as db:
        user = (await db.execute(select(LocalUser).where(LocalUser.id == wanted))).scalar_one_or_none()
        if not user:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
        from vaf.auth.sessions import end_account_sessions, remember_account_endings
        ended = await end_account_sessions(db, user.id)
        # The terminal's reset ended the rows in its own process: this one holds them too.
        await remember_account_endings(db, user.id)
        from vaf.api.auth_routes import close_account_sockets
        close_account_sockets(str(user.user_scope_id or ""))
        apps = await _apps_gone(data, user, admin, "signed out everywhere by an administrator")
    return {"ended": ended, "apps_disconnected": apps}


@router.post("/{user_id}/reset-password")
async def reset_password(user_id: str, data: Optional[ResetRequest] = None,
                         admin: Dict[str, Any] = Depends(require_admin)):
    """Reset a user's password to a freshly generated temporary one (admin only). Returns the temporary
    password ONCE so the admin can hand it over; it is hashed (Argon2) before storage, and the person
    replaces it at the next sign-in (`password_change_required`, vaf/api/auth_routes.py). A password
    changed meanwhile, by a second reset or by the account itself, stays (409, code
    ``record_changed_meanwhile``): of two resets at once only one password can work, and nobody
    is handed the other. The account's paired Veyllo Apps stay connected unless `disconnect_apps` asks
    otherwise: only the person knows whether a device was stolen or a password forgotten."""
    try:
        async with get_auth_db() as db:
            result = await db.execute(select(LocalUser).where(LocalUser.id == uuid_module.UUID(user_id)))
            user = result.scalar_one_or_none()
            if not user:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
            _refuse_unsealed(user, "/api/users reset-password")
            before = user.password_hash
            new_password = secrets.token_urlsafe(12)
            # Hashed before the row is locked: Argon2 is slow, and everybody else's write to this
            # account would wait for it.
            new_hash = await hash_password_async(new_password)
            user = await account_seal.row_for_update(db, LocalUser.id == uuid_module.UUID(user_id))
            if not user:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
            _refuse_unsealed(user, "/api/users reset-password")
            if user.password_hash != before:
                return _refusal(user_admin.UserAdminError(
                    "record_changed_meanwhile",
                    "This account was changed at the same moment, so nothing was reset. Try again.",
                    409))
            user.password_hash = new_hash
            sign_in_state.set_must_change(user, True)
            user.updated_at = utc_now_naive()
            await db.commit()
            owner_password.mirror_if_owner(user.password_hash, username=user.username,
                                           user_scope_id=user.user_scope_id, temporary=True)
            await _end_every_session(db, user)
            try:
                from vaf.core.security_events import log_security_event
                log_security_event("password_changed", username=str(user.username or ""),
                                   detail="reset by an admin in Settings")
            except Exception:
                pass
            return {"temporary_password": new_password,
                    "apps_disconnected": await _apps_gone(data, user, admin, "password reset by an administrator")}
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to reset password: %s", describe_error(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to reset password: {describe_error(e)}"
        )


class GrantRevokeRequest(BaseModel):
    """Which standing grants to take back (vaf.core.trust.revoke_standing_grants)."""
    tools: List[str] = []
    dirs: List[str] = []
    everything: bool = False


async def _scope_of_user(user_id: str) -> str:
    try:
        wanted = uuid_module.UUID(user_id)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    async with get_auth_db() as db:
        user = (await db.execute(select(LocalUser).where(LocalUser.id == wanted))).scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return str(user.user_scope_id or "")


@router.get("/{user_id}/grants")
async def user_grants(user_id: str, _: Dict[str, Any] = Depends(require_admin)):
    """What this account allowed beyond a single call (admin only): tools set to "always" or
    allowed for a chat, and trusted folders. Each skips the confirmation dialog for them."""
    import asyncio
    from vaf import list_standing_grants
    scope = await _scope_of_user(user_id)
    return await asyncio.to_thread(list_standing_grants, scope)


@router.post("/{user_id}/grants/revoke")
async def revoke_user_grants(user_id: str, data: GrantRevokeRequest,
                             _: Dict[str, Any] = Depends(require_admin)):
    """Take an account's standing grants back (admin only): the next call asks again."""
    import asyncio
    from vaf import revoke_standing_grants
    scope = await _scope_of_user(user_id)
    removed = await asyncio.to_thread(lambda: revoke_standing_grants(
        scope, tools=data.tools, dirs=data.dirs, everything=data.everything))
    return {"removed": removed}


@router.post("/{user_id}/reset-2fa")
async def reset_2fa(user_id: str, data: Optional[ResetRequest] = None,
                    admin: Dict[str, Any] = Depends(require_admin)):
    """Clear a user's 2FA (admin only): removes the stored TOTP secret and the backup codes and forces a fresh 2FA setup on
    the user's next login. Paired Veyllo Apps as in a password reset."""
    try:
        async with get_auth_db() as db:
            user = await account_seal.row_for_update(db, LocalUser.id == uuid_module.UUID(user_id))
            if not user:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
            _refuse_unsealed(user, "/api/users reset-2fa")
            sign_in_state.forget_second_factor(user)
            user.updated_at = utc_now_naive()
            await db.commit()
            await _end_every_session(db, user)
            try:
                from vaf.core.security_events import log_security_event
                log_security_event("second_factor_changed", username=str(user.username or ""),
                                   detail="reset by an administrator")
            except Exception:
                pass
            return {"message": "2FA reset; the user will set it up again on next login",
                    "apps_disconnected": await _apps_gone(data, user, admin, "2FA reset by an administrator")}
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to reset 2FA: %s", describe_error(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to reset 2FA: {describe_error(e)}"
        )


# Deletions under way. An event loop holds its tasks weakly, and one of these outlives a client
# that hung up.
_deletions: set = set()


def _refusal(e: user_admin.UserAdminError) -> JSONResponse:
    """The code travels with the sentence, so the page can say it in the admin's language; with
    the name of the stored file that could not be read, the entry in config.json that names
    old connections, or the numbers in the sentence (``params``), when that is the reason."""
    return JSONResponse(status_code=e.http_status, content={
        "detail": e.message, "code": e.code, **({"file": e.file} if e.file else {}),
        **({"entry": e.entry, "entries": list(e.entries)} if e.entry else {}),
        **({"params": e.params} if e.params else {})})


async def _to_its_end(work, doing: str):
    """Run one step of a deletion as a task of its own: a client that hangs up in the middle must
    not leave an account half ended."""
    import asyncio
    import vaf.api.whatsapp_bridge  # noqa: F401  registers its step at the end of an account
    try:
        task = asyncio.create_task(work())
        _deletions.add(task)
        task.add_done_callback(_deletions.discard)
        return await asyncio.shield(task)
    except HTTPException:
        raise
    except user_admin.UserAdminError as e:
        return _refusal(e)
    except Exception as e:
        logger.error("Failed to %s: %s", doing, describe_error(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to {doing}: {describe_error(e)}"
        )


@router.delete("/{user_id}")
async def delete_user(user_id: str, data: Literal["keep", "delete"] = "keep",
                      name: Optional[str] = None,
                      admin: Dict[str, Any] = Depends(require_admin)):
    """Delete a user account (admin only). Its logins, passwords, keys and registered numbers go
    with it. ``data`` says what becomes of what it stored: ``keep`` (also without the parameter)
    keeps it where no later account reaches it, ``delete`` removes it for good and needs the user
    name as ``name`` (400, code ``name_needed``). ``message`` as
    ever, ``data`` ("kept", "deleted" or "partly_deleted"), ``left`` (what could not be ended or
    removed yet) and, while there is a record, its ``kept_id``."""
    async def _run() -> Dict[str, Any]:
        async with get_auth_db() as db:
            result = await db.execute(
                select(LocalUser).where(LocalUser.id == uuid_module.UUID(user_id))
            )
            user = result.scalar_one_or_none()

            if not user:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="User not found"
                )
            if data == "delete":
                user_admin.confirm_name(str(user.username), name)
            report = await user_admin.delete_account(
                db, user, caller=caller_identity(admin), delete_data=data == "delete",
                by=str(admin.get("username") or ""))
            return {"message": "User deleted successfully", **report}

    return await _to_its_end(_run, "delete user")
