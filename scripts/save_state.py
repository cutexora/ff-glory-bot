#!/usr/bin/env python3
"""Create an encrypted snapshot of the engine SQLite database."""
import os
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from state_crypto import encrypt_file

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "engine" / "gojo.db"
TMP = ROOT / ".state.db.tmp"
OUT = ROOT / "state.enc"


def main():
    if not DB.exists():
        print("No engine database yet; skipping state save.")
        return 0
    key = os.environ.get("STATE_KEY", "").strip()
    if not key:
        print("STATE_KEY is missing.", file=sys.stderr)
        return 1

    if TMP.exists():
        TMP.unlink()
    source = sqlite3.connect(str(DB), timeout=30)
    try:
        source.execute("PRAGMA wal_checkpoint(FULL);")
        target = sqlite3.connect(str(TMP))
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()

    try:
        encrypt_file(TMP, OUT, key)
        print(f"Encrypted state saved: {OUT} ({OUT.stat().st_size} bytes)")
        return 0
    finally:
        if TMP.exists():
            TMP.unlink()


if __name__ == "__main__":
    raise SystemExit(main())
