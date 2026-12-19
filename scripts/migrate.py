"""Brings the database up to date (the API also does this when it starts):  python scripts/migrate.py"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.migrate import run  # noqa: E402

if __name__ == "__main__":
    print("Applied: " + (", ".join(run()) or "nothing, the database is up to date"))
