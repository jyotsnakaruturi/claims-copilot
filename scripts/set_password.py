"""
Sets a new password for a user (for example to replace the demo password on a server).

    python scripts/set_password.py admin@example.com
    docker compose exec backend python /srv/scripts/set_password.py admin@example.com     (on the VM)

The password is typed at a hidden prompt, never passed on the command line.
"""

from __future__ import annotations

import getpass
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.db import connect  # noqa: E402
from app.events import audit  # noqa: E402


def main():
    if len(sys.argv) != 2:
        sys.exit("Usage: python scripts/set_password.py <email>")
    email = sys.argv[1].strip().lower()
    password = getpass.getpass(f"New password for {email}: ")
    if len(password) < 10:
        sys.exit("Use at least 10 characters.")
    if password != getpass.getpass("Type it again: "):
        sys.exit("The two passwords do not match.")
    with connect() as conn:
        row = conn.execute("UPDATE users SET password_hash = crypt(%s, gen_salt('bf')), password_changed_at = %s "
                           "WHERE lower(email) = %s RETURNING id", (password, datetime.now(timezone.utc), email)).fetchone()
        if not row:
            sys.exit(f"No user {email}")
        audit(conn, "set_password_script", row["id"], "password_changed", "user", row["id"])
    print(f"Password changed for {email}.")


if __name__ == "__main__":
    main()
