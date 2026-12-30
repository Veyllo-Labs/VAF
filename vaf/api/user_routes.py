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
- DELETE /api/users/{id}  - Delete user (Admin only)
- POST /api/users/{id}/sign-out - End every session of the user and close its sockets (Admin only)
"""

import logging
import secrets
import uuid as uuid_module
from datetime import datetime, timezone
from vaf import describe_error

def _utc_now_naive():
    """Return naive UTC datetime for DB columns that use DateTime without timezone."""
    return datetime.now(timezone.utc).replace(tzinfo=None)
from typing import Any, Dict, Optional, List

from fastapi import APIRouter, Depends, HTTPException, status, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from vaf.auth.models import LocalUser, UserRole
from vaf.auth.database import get_auth_db
from vaf.auth.crypto import hash_password_async
from vaf.auth import account_seal, owner_password
from vaf.core.config import get_local_admin_scope_id, get_local_admin_username, is_admin_identity

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/users", tags=["users"])


def _current_user(request: Request) -> Dict[str, Any]:
    """Current user from auth middleware or local admin (localhost)."""
    user = getattr(request.state, "user", None)
    if user and isinstance(user, dict):
        return user
    return {
        "username": "admin",
        "role": "admin",
        "user_scope_id": str(get_local_admin_scope_id()),
    }


def caller_is_admin(request: Request) -> bool:
    """Whether the caller has admin rights: `config.is_admin_identity` over the role and the
    scope the request was authenticated with (the tokenless desktop is the local admin).

    The one answer every route gives. The routes used to carry checks of their own (the
    Telegram, WhatsApp and Discord routes, the supervisor, the voice catalog) and they
    disagreed: a second admin account was an admin for Discord and for the config save, an
    ordinary user for Telegram and WhatsApp (their checks knew only the local admin's
    scope), and `require_admin` knew only the role. Read from the request as it was
    authenticated, never from `config_routes.get_current_user_or_local_admin`, which fills a
    missing scope with the local admin's and would make a scope-less account an admin here."""
    user = _current_user(request)
    return is_admin_identity(user.get("role"), user.get("user_scope_id"))


# What a sign-in that names no account is told: it has to sign in again, nothing else helps.
UNLINKED_SIGN_IN = "This sign-in is not linked to an account. Sign out and sign in again."


def request_account(request: Request) -> Dict[str, str]:
    """The account a request acts for, as {"user_scope_id", "username"}, read strictly.

    The tokenless desktop, which carries no identity on the request (the same case
    `caller_is_admin` reads as the local admin), is the local admin. An authenticated request
    must carry BOTH its scope and its name: one without either is refused (400,
    `UNLINKED_SIGN_IN`). A lenient reader fills a missing scope or name with the local admin's,
    which is right for nobody: a write through it lands on the admin's entries, a send goes
    out through the admin's process, a read shows the admin's chats. One rule for every
    WhatsApp and every Telegram route that acts for an account; the WhatsApp module's
    `get_current_vaf_user` delegates here, the Telegram one is gone, and the contact routes
    still carry a lenient `get_current_vaf_user` of their own. This rule used to be two
    copies that disagreed (one accepted a scope without a name and then read the caller as
    the local admin).

    The WhatsApp start, stop and restart read it for anybody who is not an admin, because
    they act on that account's own process. Routes that read no account are not covered: the
    Telegram and Discord bot switches and the Telegram verification. The WhatsApp chat
    history asks the session gate with the authenticated scope instead
    (`session_access_allowed`), which refuses a non-admin caller without one."""
    user = getattr(request.state, "user", None)
    if not user or not isinstance(user, dict):
        return {"user_scope_id": str(get_local_admin_scope_id()), "username": get_local_admin_username()}
    scope = str(user.get("user_scope_id") or "").strip()
    name = str(user.get("username") or "").strip()
    if not scope or not name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=UNLINKED_SIGN_IN)
    return {"user_scope_id": scope, "username": name}


def require_admin(request: Request) -> Dict[str, Any]:
    """Dependency: the caller must have admin rights (`caller_is_admin`)."""
    user = _current_user(request)
    if not is_admin_identity(user.get("role"), user.get("user_scope_id")):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an admin can do this.",
        )
    return user


# --- Request/Response Models ---

async def count_other_active_admins(db, target_id) -> int:
    """How many ACTIVE admins besides this one - the number both lockout guards need.

    Shared rather than written twice: the two call sites disagreeing about whether
    ``is_active`` counts is exactly how the delete route ended up permitting the lockout
    the update route refuses.
    """
    result = await db.execute(
        select(LocalUser).where(
            LocalUser.role == "admin",
            LocalUser.is_active == True,  # noqa: E712 - SQLAlchemy column comparison
            LocalUser.id != target_id,
        )
    )
    return len(result.scalars().all())


def _refuse_unsealed(user, where: str) -> None:
    """An admin edit of a row changed outside VAF would re-seal whatever was put there:
    refused (409); deleting the account stays possible, and the terminal can reset it."""
    if not account_seal.check(user, where=where):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=account_seal.REFUSAL_EDIT)


def caller_identity(caller: dict) -> tuple:
    """The (id, scope) of whoever is making the request, from the auth middleware's dict.

    The key is ``user_id``: the middleware maps the JWT ``sub`` claim onto that name
    (vaf/auth/middleware.py). Reading ``sub`` here yields None on every request and
    silently disables the id half of the self-check - it did, until a review measured it.
    The tokenless local-admin caller has no id at all, which is why the scope is the
    second half rather than a nicety.
    """
    caller = caller or {}
    return caller.get("user_id") or caller.get("sub"), caller.get("user_scope_id")


def refuse_dangerous_user_change(*, caller_id, caller_scope, target_id, target_scope,
                                 target_role, target_active, other_active_admins: int,
                                 new_role=None, new_is_active=None, deleting: bool = False):
    """Refusal reasons for changes that would saw off the branch someone sits on.

    ONE function for both the update and the delete route, because they can reach the same
    lockout by three different doors - deactivate, demote, delete - and a rule that lives
    in only one of them is not a rule. (Measured: the delete route's own guard counted
    admin rows by EXISTENCE, so deleting the last ACTIVE admin was allowed whenever a
    deactivated admin row remained. That leaves an instance where no admin can sign in,
    which flips it back to "needs setup" and re-opens the unauthenticated bootstrap
    endpoint to the LAN.)

    Self-protection: you cannot deactivate, demote or delete YOUR OWN account - the
    session issuing the request would keep rights its account no longer has, and another
    admin can always do it for you. Last-admin protection: nobody may deactivate, demote
    or delete the last ACTIVE admin. "Active" is the operative word - an
    existing-but-deactivated admin cannot log in to repair anything, so counting rows
    would call a system repairable that is not.

    Self is matched by id AND by scope; see :func:`caller_identity`. Returns a readable
    reason, or None to allow.
    """
    is_admin_target = (target_role or "").lower() == "admin"
    losing_access = deleting or (new_is_active is False and bool(target_active))
    demoting = (
        not deleting
        and new_role is not None
        and str(new_role).lower() != "admin"
        and is_admin_target
    )
    if not losing_access and not demoting:
        return None

    is_self = bool(
        (caller_id and target_id and str(caller_id) == str(target_id))
        or (caller_scope and target_scope and str(caller_scope) == str(target_scope))
    )
    if is_self and deleting:
        return "You cannot delete your own account - another admin can."
    if is_self and losing_access:
        return "You cannot deactivate your own account - another admin can."
    if is_self and demoting:
        return "You cannot remove your own admin role - another admin can."
    if is_admin_target and other_active_admins == 0:
        return (
            "Cannot delete the last active admin account."
            if deleting else
            "Cannot deactivate or demote the last active admin account."
        )
    return None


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
                    "sealed": account_seal.is_sealed(user),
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
async def create_user(data: UserCreate, _: Dict[str, Any] = Depends(require_admin)):
    """Create a new user account (admin only)."""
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
                )
            except UserAdminError as e:
                # The code travels with the sentence, so the user editor can say a refused
                # password (`password_too_short`, `password_common`) in the admin's language.
                return JSONResponse(status_code=e.http_status,
                                    content={"detail": e.message, "code": e.code})

            return {
                "id": str(user.id),
                "username": user.username,
                "temporary_password": password if not data.password else None,
                "message": "User created successfully"
            }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to create user: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to create user: {describe_error(e)}"
        )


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
                "tools": user.permissions.get("tools", []) if user.permissions else [],
                "workflows": user.permissions.get("workflows", []) if user.permissions else [],
                "confirmation_bypass": bool(user.permissions.get("confirmation_bypass")) if user.permissions else False,
                "created_at": user.created_at.isoformat() if user.created_at else None,
                "last_login": user.last_login.isoformat() if user.last_login else None,
            }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to get user: {e}")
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


async def _forget_whatsapp_login(username: str, scope: str) -> None:
    """A deleted account's WhatsApp ends with it: its process stops and its login and picture
    cache are removed (`whatsapp_bridge.forget_account_login`), so an account created later
    under the same name does not run it. Off the event loop (it waits for a process to end);
    never raises, the deletion stands either way."""
    if not str(username or "").strip():
        return
    try:
        import asyncio
        from vaf.api.whatsapp_bridge import forget_account_login
        await asyncio.to_thread(forget_account_login, username, scope)
    except Exception as e:
        logger.warning(f"The deleted account's WhatsApp login was not removed: {describe_error(e)}")


async def _forget_held_files(scope: str) -> None:
    """The files kept with a deleted account's waiting messages go with it. Never raises, the
    deletion stands either way."""
    try:
        import asyncio
        from vaf.core.channel_message_store import forget_held_files
        await asyncio.to_thread(forget_held_files, scope)
    except Exception as e:
        logger.warning(f"The deleted account's waiting files were not removed: {describe_error(e)}")


@router.put("/{user_id}")
async def update_user(user_id: str, data: UserUpdate, admin: Dict[str, Any] = Depends(require_admin)):
    """Update a user's details (admin only)."""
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

            # What the change takes away decides what happens to work already running.
            old_permissions = dict(user.permissions or {})
            was_active = bool(user.is_active)
            demoted = (data.role is not None
                       and is_admin_identity(user.role, user.user_scope_id)
                       and not is_admin_identity(data.role, user.user_scope_id))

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
            user.updated_at = _utc_now_naive()
            scope = str(user.user_scope_id)
            narrowed = (
                (data.tools is not None and _narrowed(old_permissions.get("tools"), data.tools))
                or (data.workflows is not None
                    and _narrowed(old_permissions.get("workflows"), data.workflows))
                or (data.confirmation_bypass is False and old_permissions.get("confirmation_bypass") is True)
            )

            await db.commit()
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
        logger.error(f"Failed to update user: {e}")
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
async def sign_out_everywhere(user_id: str, _: Dict[str, Any] = Depends(require_admin)):
    """Sign an account out everywhere (admin only): every session of it ends and its open
    sockets close. `vaf users reset-password` asks this of the running service after it ended
    the sessions in the database itself: only the service holds the sockets, and a socket is
    checked only at its handshake, so an intruder's open chat stayed until a restart."""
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
    return {"ended": ended}


@router.post("/{user_id}/reset-password")
async def reset_password(user_id: str, _: Dict[str, Any] = Depends(require_admin)):
    """Reset a user's password to a freshly generated temporary one (admin only). Returns the temporary
    password ONCE so the admin can hand it over; it is hashed (Argon2) before storage."""
    try:
        async with get_auth_db() as db:
            result = await db.execute(select(LocalUser).where(LocalUser.id == uuid_module.UUID(user_id)))
            user = result.scalar_one_or_none()
            if not user:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
            _refuse_unsealed(user, "/api/users reset-password")
            new_password = secrets.token_urlsafe(12)
            user.password_hash = await hash_password_async(new_password)
            user.updated_at = _utc_now_naive()
            await db.commit()
            owner_password.mirror_if_owner(user.password_hash, username=user.username,
                                           user_scope_id=user.user_scope_id)
            await _end_every_session(db, user)
            try:
                from vaf.core.security_events import log_security_event
                log_security_event("password_changed", username=str(user.username or ""),
                                   detail="reset by an admin in Settings")
            except Exception:
                pass
            return {"temporary_password": new_password}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to reset password: {e}")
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
async def reset_2fa(user_id: str, _: Dict[str, Any] = Depends(require_admin)):
    """Clear a user's 2FA (admin only): removes the stored TOTP secret and forces a fresh 2FA setup on
    the user's next login."""
    try:
        async with get_auth_db() as db:
            result = await db.execute(select(LocalUser).where(LocalUser.id == uuid_module.UUID(user_id)))
            user = result.scalar_one_or_none()
            if not user:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
            _refuse_unsealed(user, "/api/users reset-2fa")
            user.totp_secret = None
            user.totp_nonce = None
            user.requires_2fa_setup = True
            user.updated_at = _utc_now_naive()
            await db.commit()
            await _end_every_session(db, user)
            return {"message": "2FA reset; the user will set it up again on next login"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to reset 2FA: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to reset 2FA: {describe_error(e)}"
        )


@router.delete("/{user_id}")
async def delete_user(user_id: str, admin: Dict[str, Any] = Depends(require_admin)):
    """Delete a user account (admin only)."""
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

            # Same three rules as the update route, through the same function: deleting is
            # the third door to the identical lockout, and this guard used to count admin
            # ROWS - so with a deactivated admin row present, the last ACTIVE admin could
            # be deleted and nobody could sign in to repair it.
            caller_id, caller_scope = caller_identity(admin)
            reason = refuse_dangerous_user_change(
                caller_id=caller_id,
                caller_scope=caller_scope,
                target_id=user.id,
                target_scope=user.user_scope_id,
                target_role=user.role,
                target_active=user.is_active,
                deleting=True,
                other_active_admins=await count_other_active_admins(db, user.id),
            )
            if reason:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=reason)

            scope = str(user.user_scope_id)
            username = str(getattr(user, "username", "") or "")
            await db.delete(user)
            await db.commit()

            # The token, the queued turns, the sub-agents and the sockets of a deleted account
            # end now, not when the token expires.
            await _apply_access_change(scope, revoke=True)
            await _forget_whatsapp_login(username, scope)
            await _forget_held_files(scope)

            return {"message": "User deleted successfully"}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to delete user: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to delete user: {describe_error(e)}"
        )
