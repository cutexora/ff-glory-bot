#!/usr/bin/env python3
"""Restore the encrypted engine SQLite database for a workflow run."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from state_crypto import decrypt_file

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / "state.enc"
DB = ROOT / "engine" / "gojo.db"


def main():
    if not STATE.exists():
        print("No encrypted state present; starting fresh.")
        DB.unlink(missing_ok=True)
        return 0
    key = os.environ.get("STATE_KEY", "").strip()
    if not key:
        print("STATE_KEY is missing.", file=sys.stderr)
        return 1
    decrypt_file(STATE, DB, key)
    print(f"State restored: {DB} ({DB.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
