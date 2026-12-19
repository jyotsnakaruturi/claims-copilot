from __future__ import annotations

from datetime import date

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..auth import User, authenticate, create_token, current_user
from ..db import get_db
from ..events import audit

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginIn(BaseModel):
    email: str
    password: str


class RegisterIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=100)
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    phone: str | None = None
    password: str = Field(min_length=8, max_length=100)
    date_of_birth: date | None = None
    insurer: str | None = Field(default=None, max_length=40)  # code from GET /auth/insurers; needed if there is more than one


def user_out(u: User) -> dict:
    return {"id": u.id, "role": u.role, "email": u.email, "full_name": u.full_name, "approval_limit": u.approval_limit}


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


@router.get("/insurers")
def insurers(conn: psycopg.Connection = Depends(get_db)):
    """Insurance companies a new customer can choose from (names only)."""
    return conn.execute("SELECT code, name FROM tenants WHERE is_active ORDER BY name").fetchall()


@router.post("/register", status_code=201)
def register(body: RegisterIn, conn: psycopg.Connection = Depends(get_db)):
    """Customers create their own account. Staff accounts are created by an admin."""
    if conn.execute("SELECT 1 FROM users WHERE lower(email) = lower(%s)", (body.email,)).fetchone():
        raise HTTPException(409, "An account with this email already exists")
    tenants = conn.execute("SELECT id, code FROM tenants WHERE is_active").fetchall()
    tenant = next((t for t in tenants if t["code"] == body.insurer), None)
    if tenant is None and body.insurer is None and len(tenants) == 1:
        tenant = tenants[0]
    if tenant is None:
        raise HTTPException(422, "Please choose your insurance company")
    row = conn.execute(
        "INSERT INTO users (full_name, email, phone, password_hash, role, date_of_birth, tenant_id) "
        "VALUES (%s, %s, %s, crypt(%s, gen_salt('bf')), 'customer', %s, %s) RETURNING id",
        (body.full_name.strip(), body.email.strip().lower(), body.phone, body.password, body.date_of_birth, tenant["id"])).fetchone()
    user = User(row["id"], "customer", body.email.strip().lower(), body.full_name.strip(), tenant_id=tenant["id"])
    audit(conn, user.email, user.id, "registered", "user", user.id)
    return {"token": create_token(user), "user": user_out(user)}


@router.get("/me")
def me(user: User = Depends(current_user)):
    return user_out(user)
