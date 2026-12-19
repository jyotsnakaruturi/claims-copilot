from __future__ import annotations

from datetime import datetime, timezone

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..auth import User, authenticate, create_token, signed_in
from ..db import connect, get_db
from ..events import audit

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginIn(BaseModel):
    email: str
    password: str


class PasswordIn(BaseModel):
    current_password: str = Field(max_length=100)
    new_password: str = Field(min_length=8, max_length=72)  # bcrypt reads no more than 72 bytes


def user_out(u: User) -> dict:
    return {"id": u.id, "role": u.role, "email": u.email, "full_name": u.full_name, "approval_limit": u.approval_limit,
            "must_change_password": u.must_change_password}


@router.post("/login")
def login(body: LoginIn, conn: psycopg.Connection = Depends(get_db)):
    user = authenticate(conn, body.email, body.password)
    if not user:
        known = conn.execute("SELECT id FROM users WHERE lower(email) = lower(%s)", (body.email.strip(),)).fetchone()
        audit(conn, body.email[:100], known and known["id"], "login_failed", "user", known and known["id"], role="unknown")
        conn.commit()  # raising would roll the record back
        raise HTTPException(401, "Wrong email or password")
    audit(conn, user.email, user.id, "login", "user", user.id)
    return {"token": create_token(user), "user": user_out(user)}


@router.post("/password")
def change_password(body: PasswordIn, user: User = Depends(signed_in)):
    """Also the first step for everyone an admin added. Returns a new login; the ones from before stop working."""
    if body.new_password == body.current_password:
        raise HTTPException(422, "Choose a password different from the present one")
    # The time comes from the same clock as the login tokens, not from the database
    with connect() as conn:  # on their own connection customers may not change any account (row-level security)
        if not authenticate(conn, user.email, body.current_password):
            raise HTTPException(422, "The present password is not right")
        conn.execute("UPDATE users SET password_hash = crypt(%s, gen_salt('bf')), must_change_password = FALSE, "
                     "password_changed_at = %s WHERE id = %s", (body.new_password, datetime.now(timezone.utc), user.id))
        audit(conn, user.email, user.id, "password_changed", "user", user.id)
    user.must_change_password = False
    return {"token": create_token(user), "user": user_out(user)}


@router.get("/me")
def me(user: User = Depends(signed_in)):
    return user_out(user)
