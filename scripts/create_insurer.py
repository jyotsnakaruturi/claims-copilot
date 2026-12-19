"""
Adds another insurance company (tenant) and its first staff account. Its claims, files, reports and users are
separate from every other insurer's: the API and the database's row-level security both enforce it.

    python scripts/create_insurer.py northstar "Northstar Motor Insurance" admin@northstar.example "Nisha Varma"

The password is typed at a hidden prompt, never passed on the command line. The new admin then adds the other staff
and the customers with their policies on the Users page. Nobody can create an account alone.
"""

from __future__ import annotations

import argparse
import getpass
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.db import connect  # noqa: E402
from app.events import audit  # noqa: E402


def create(conn, code: str, name: str, email: str, full_name: str, password: str) -> int:
    if not re.fullmatch(r"[a-z0-9-]{2,30}", code):
        raise ValueError("The code may have 2 to 30 small letters, digits and dashes")
    if len(password) < 10:
        raise ValueError("Use a password of at least 10 characters")
    if conn.execute("SELECT 1 FROM tenants WHERE code = %s", (code,)).fetchone():
        raise ValueError(f"The insurer {code} already exists")
    if conn.execute("SELECT 1 FROM users WHERE lower(email) = lower(%s)", (email,)).fetchone():
        raise ValueError(f"{email} already has an account")
    tenant = conn.execute("INSERT INTO tenants (code, name) VALUES (%s, %s) RETURNING id", (code, name)).fetchone()["id"]
    user = conn.execute("INSERT INTO users (tenant_id, full_name, email, password_hash, role) "
                        "VALUES (%s, %s, lower(%s), crypt(%s, gen_salt('bf')), 'admin') RETURNING id",
                        (tenant, full_name, email, password)).fetchone()["id"]
    audit(conn, "create_insurer_script", user, "user_created", "user", user, {"insurer": code, "role": "admin"})
    return tenant


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("code", help="short code, for example northstar")
    parser.add_argument("name", help="name of the company")
    parser.add_argument("email", help="email of the first admin")
    parser.add_argument("full_name", help="name of the first admin")
    args = parser.parse_args()
    password = getpass.getpass(f"Password for {args.email}: ")
    if password != getpass.getpass("Type it again: "):
        sys.exit("The two passwords do not match.")
    try:
        with connect() as conn:
            create(conn, args.code, args.name, args.email, args.full_name, password)
    except ValueError as e:
        sys.exit(str(e))
    print(f"Created {args.name} ({args.code}) with the admin {args.email}.")


if __name__ == "__main__":
    main()
