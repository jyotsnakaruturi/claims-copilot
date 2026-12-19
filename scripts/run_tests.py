"""
Runs all backend tests, two files at a time (TEST_JOBS changes that; more needs more memory). Each file has its own
test database and bucket, so they cannot disturb each other.

    backend\\.venv\\Scripts\\python.exe scripts\\run_tests.py            (needs: docker compose up -d)
    backend\\.venv\\Scripts\\python.exe scripts\\run_tests.py casework   (only the files whose name contains "casework")

Each part writes a JUnit file to data/generated/test_results/, which scripts/make_evidence.py turns into a report.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "data" / "generated" / "test_results"


def main() -> int:
    wanted = sys.argv[1:]
    files = [f for f in sorted((ROOT / "backend" / "tests").glob("test_*.py")) if not wanted or any(w in f.stem for w in wanted)]
    RESULTS.mkdir(parents=True, exist_ok=True)
    started, failed = time.time(), 0

    def run(f: Path) -> tuple[str, int]:
        name = f.stem.removeprefix("test_")
        with open(RESULTS / f"{name}.log", "w", encoding="utf-8") as log:
            code = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"tests/{f.name}", f"--junitxml={RESULTS / name}.xml"],
                cwd=ROOT / "backend", env={**os.environ, "TEST_SUITE": name, "PYTHONIOENCODING": "utf-8"},
                stdout=log, stderr=subprocess.STDOUT).returncode
        return name, code

    with ThreadPoolExecutor(int(os.environ.get("TEST_JOBS", "2"))) as pool:
        for name, code in pool.map(run, files):
            lines = (RESULTS / f"{name}.log").read_text(encoding="utf-8", errors="replace").strip().splitlines()
            print(f"{name:<12} {'passed' if code == 0 else 'FAILED'}  {lines[-1] if lines else ''}", flush=True)
            if code:
                failed += 1
                print("\n".join(line for line in lines if line.startswith(("FAILED", "ERROR", "E  ")))[:6000])
    print(f"\n{time.time() - started:.0f} seconds; details in {RESULTS}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
