# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
SQLAlchemy models for VAF Local Network Authentication.

Tables:
- local_users: Local user accounts (Argon2 password, optional TOTP 2FA)
- user_sessions: Active JWT sessions with device info
"""

import unicodedata
import uuid
from enum import Enum
from sqlalchemy import (
    Column,
    String,
    DateTime,
    ForeignKey,
    LargeBinary,
    Boolean,
    Index,
)
from sqlalchemy.orm import relationship
from sqlalchemy.dialects.postgresql import UUID, JSONB

from vaf.auth.sessions import utc_now_naive
from vaf.memory.models import Base


def name_keys(typed: str) -> list:
    """What a typed user name is looked up by, in this order: as it was typed, then in composed
    form, each in small letters. New names are stored composed, while a keyboard or a paste on
    macOS gives "é" as two characters; a name from before that rule is stored as it was typed."""
    lowered = str(typed or "").strip().lower()
    return list(dict.fromkeys((lowered, unicodedata.normalize("NFC", lowered))))


async def accounts_named(db, typed: str, *columns, where=()) -> list:
    """The accounts a typed name means: one, none, or several when nothing tells them apart. The
    one stored exactly as it was typed comes first, then the one in composed form, then those
    that match in small letters (`name_keys`): accounts from before the rules on names can
    differ in capitals alone. ``columns`` are read in place of the whole account, and come back
    as a row."""
    from sqlalchemy import func, or_, select
    exact = str(typed or "").strip()
    exact, keys = [exact, unicodedata.normalize("NFC", exact)], name_keys(typed)
    rows = (await db.execute(select(LocalUser.username, *(columns or (LocalUser,))).where(
        or_(LocalUser.username.in_(exact), func.lower(LocalUser.username).in_(keys)),
        *where))).all()

    def rank(name: str) -> int:
        if name in exact:
            return exact.index(name)
        return 2 + [*keys, name.lower()].index(name.lower())

    best = min((rank(row[0]) for row in rows), default=0)
    return [row if columns else row[1] for row in rows if rank(row[0]) == best]


async def account_named(db, typed: str, *columns, where=()):
    """The account a typed name means, or None, also when it means more than one: nobody is
    chosen then. The one lookup of the sign-in and of the rules about a name; the terminal says
    which accounts they are (`user_admin.find_user`)."""
    found = await accounts_named(db, typed, *columns, where=where)
    return found[0] if len(found) == 1 else None


class UserRole(str, Enum):
    """Role for RBAC."""

    ADMIN = "admin"
    USER = "user"
    GUEST = "guest"


class LocalUser(Base):
    """
    Local user account for network access.

    Passwords hashed with Argon2id. TOTP secrets encrypted at rest (AES-256-GCM).
    """

    __tablename__ = "local_users"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    username = Column(String(50), unique=True, nullable=False, index=True)
    password_hash = Column(String(255), nullable=False)  # Argon2
    role = Column(String(20), nullable=False, default="user")  # admin, user, guest
    totp_secret = Column(LargeBinary, nullable=True)  # Encrypted
    totp_nonce = Column(LargeBinary, nullable=True)
    permissions = Column(JSONB, default=dict)  # {"tools": [], "workflows": []}
    user_scope_id = Column(UUID(as_uuid=True), unique=True, default=uuid.uuid4)
    is_active = Column(Boolean, default=True)
    requires_2fa_setup = Column(Boolean, default=True)
    created_at = Column(DateTime, default=utc_now_naive)
    updated_at = Column(DateTime, default=utc_now_naive, onupdate=utc_now_naive, nullable=False)
    last_login = Column(DateTime, nullable=True)
    # HMAC over the columns that grant a login or authority, keyed outside the database
    # (vaf/auth/account_seal.py). Set by a mapper hook on every write, never by hand.
    seal = Column(String(80), nullable=True)

    sessions = relationship("UserSession", back_populates="user", cascade="all, delete-orphan")

    def __repr__(self) -> str:
        return f"<LocalUser(username='{self.username}', role='{self.role}')>"


class UserSession(Base):
    """
    Active session for a JWT token.

    token_hash is SHA-256 of the JWT for lookup; device_info stores ip, user_agent, device_type.
    """

    __tablename__ = "user_sessions"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("local_users.id", ondelete="CASCADE"), nullable=False)
    token_hash = Column(String(64), unique=True, index=True)  # SHA-256 of JWT
    device_info = Column(JSONB)  # {ip, user_agent, device_type}
    created_at = Column(DateTime, default=utc_now_naive)
    expires_at = Column(DateTime, nullable=False)
    last_activity = Column(DateTime, default=utc_now_naive, nullable=False)
    is_active = Column(Boolean, default=True)
    is_2fa_verified = Column(Boolean, default=False, nullable=False)

    user = relationship("LocalUser", back_populates="sessions")


Index("ix_user_sessions_user_id", UserSession.user_id)
Index("ix_user_sessions_expires", UserSession.expires_at)


# Every ORM write of an account re-seals it, after checking the old seal (vaf/auth/account_seal.py).
from vaf.auth import account_seal as _account_seal  # noqa: E402

_account_seal.install(LocalUser)

