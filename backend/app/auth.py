"""
Login and role-based access.

Passwords are bcrypt hashes made by PostgreSQL's pgcrypto (same as the demo users in db/init.sql),
so checking one is a single SQL query and no password ever leaves the database.
A JWT carries the user id and role; every API route and every MCP tool checks it.
Accounts are created by an admin only. The first password is a temporary one: until the person has chosen their own,
the login opens nothing but the page for that.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import jwt
import psycopg
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .config import settings
from .db import connect, get_db, scope

ROLES = ("customer", "approver", "manager", "admin")
REVIEWERS = ("approver", "manager")
SYSTEM_ROLE = "system"  # the LangGraph workflow and background jobs

bearer = HTTPBearer(auto_error=False)


@dataclass
class User:
    id: int | None
    role: str
    email: str
    full_name: str
    approval_limit: float | None = None
    tenant_id: int | None = None      # the insurer this person belongs to (None = the workflow)
    must_change_password: bool = False  # still has the password an admin typed in

    @property
    def is_system(self) -> bool:
        return self.role == SYSTEM_ROLE


_COLUMNS = "id, role, email, full_name, approval_limit, tenant_id, must_change_password, password_changed_at"
CHOOSE_PASSWORD = "Please choose your own password first"


def _user(row: dict) -> User:
    return User(row["id"], row["role"], row["email"], row["full_name"],
                float(row["approval_limit"]) if row["approval_limit"] is not None else None, row["tenant_id"],
                row["must_change_password"])


def create_token(user: User, minutes: int | None = None) -> str:
    payload = {
        "sub": str(user.id) if user.id is not None else SYSTEM_ROLE,
        "role": user.role,
        "email": user.email,
        "name": user.full_name,
        "iat": datetime.now(timezone.utc),
        "exp": datetime.now(timezone.utc) + timedelta(minutes=minutes or settings.jwt_expire_minutes),
    }
    return jwt.encode(payload, settings.jwt_secret or "dev-only-secret", algorithm="HS256")


def system_token() -> str:
    """Token for the workflow's own tool calls (short-lived)."""
    return create_token(User(id=None, role=SYSTEM_ROLE, email="workflow@system", full_name="Claims workflow"), 30)


class AuthError(Exception):
    pass


def decode_token(token: str) -> dict:
    try:
        return jwt.decode(token, settings.jwt_secret or "dev-only-secret", algorithms=["HS256"])
    except jwt.ExpiredSignatureError as e:
        raise AuthError("Login expired, please log in again") from e
    except jwt.PyJWTError as e:
        raise AuthError("Invalid login token") from e


def user_from_token(token: str, conn: psycopg.Connection | None = None) -> User:
    """Checks the token and that the user still exists and is active (roles can change)."""
    claims = decode_token(token)
    if claims.get("role") == SYSTEM_ROLE:
        return User(id=None, role=SYSTEM_ROLE, email=claims.get("email", ""), full_name=claims.get("name", ""))

    def load(c: psycopg.Connection):
        return c.execute(
            f"SELECT {_COLUMNS} FROM users WHERE id = %s AND is_active "
            "AND tenant_id IN (SELECT id FROM tenants WHERE is_active)", (int(claims["sub"]),)).fetchone()

    if conn is not None:
        row = load(conn)
    else:
        with connect() as c:
            row = load(c)
    if not row:
        raise AuthError("User not found or deactivated")
    if row["password_changed_at"] and claims.get("iat", 0) < int(row["password_changed_at"].timestamp()):
        raise AuthError("The password was changed, please log in again")
    return _user(row)


def authenticate(conn: psycopg.Connection, email: str, password: str) -> User | None:
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM users WHERE tenant_id IN (SELECT id FROM tenants WHERE is_active) "
        "AND lower(email) = lower(%s) AND is_active AND password_hash = crypt(%s, password_hash)",
        (email.strip(), password)).fetchone()
    if not row:
        return None
    return _user(row)


def require_token_role(token: str, *roles: str) -> User:
    """Used by MCP tools: the token must belong to one of `roles` (the workflow's system role always passes)."""
    user = user_from_token(token)
    if user.must_change_password:
        raise PermissionError(CHOOSE_PASSWORD)
    if not user.is_system and user.role not in roles:
        raise PermissionError(f"Role '{user.role}' may not use this tool")
    return user


# --- FastAPI dependencies ---------------------------------------------------

def signed_in(creds: HTTPAuthorizationCredentials | None = Depends(bearer),
              conn: psycopg.Connection = Depends(get_db)) -> User:
    """Who is logged in, also someone who still has to choose a password. Every other route needs current_user."""
    if creds is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not logged in")
    try:
        user = user_from_token(creds.credentials, conn)
    except AuthError as e:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(e)) from e
    if user.is_system:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "System tokens cannot call the API")
    scope(conn, user)  # from here PostgreSQL only shows this person's insurer (and a customer's own claims)
    return user


def current_user(user: User = Depends(signed_in)) -> User:
    if user.must_change_password:
        raise HTTPException(status.HTTP_403_FORBIDDEN, CHOOSE_PASSWORD)
    return user


def require_roles(*roles: str):
    def check(user: User = Depends(current_user)) -> User:
        if user.role not in roles:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"This needs role: {', '.join(roles)}")
        return user
    return check
