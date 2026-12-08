"""
OpsPilot Encrypted Database Backup & Isolated Restore Verification Tool
- Creates an online consistent SQLite backup (or pg_dump for PostgreSQL)
- Encrypts backup bytes using authenticated encryption (Fernet via ENCRYPTION_KEY)
- Verifies restore in an isolated temporary directory without touching the live database
"""

import argparse
import datetime
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from typing import Dict, Any

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
BACKEND_DIR = os.path.join(PROJECT_ROOT, "backend")
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app.core.config import settings
from app.core.encryption import _get_cipher


CRITICAL_TABLES = [
    "users",
    "workspaces",
    "workspace_members",
    "approval_requests",
    "audit_logs",
]


def create_encrypted_backup(output_dir: str) -> str:
    os.makedirs(output_dir, exist_ok=True)
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S")
    db_url = settings.DATABASE_URL

    with tempfile.TemporaryDirectory() as tmpdir:
        if db_url.startswith("sqlite"):
            raw_path = db_url.split("///", 1)[-1]
            src_path = os.path.abspath(os.path.join(PROJECT_ROOT, raw_path)) if not os.path.isabs(raw_path) else raw_path
            if not os.path.exists(src_path):
                raise FileNotFoundError(f"SQLite database not found at {src_path}")
            raw_backup = os.path.join(tmpdir, f"opspilot_{ts}.db")
            src_conn = sqlite3.connect(src_path)
            dst_conn = sqlite3.connect(raw_backup)
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
                src_conn.close()
            ext = "db.enc"
        elif db_url.startswith("postgresql"):
            sync_url = db_url.replace("+asyncpg", "")
            raw_backup = os.path.join(tmpdir, f"opspilot_{ts}.sql")
            subprocess.run(["pg_dump", sync_url, "-f", raw_backup], check=True)
            ext = "sql.enc"
        else:
            raise ValueError(f"Unsupported database URL scheme for backup: {db_url.split(':', 1)[0]}")

        with open(raw_backup, "rb") as f:
            plaintext = f.read()

    encrypted = _get_cipher().encrypt(plaintext)
    out_path = os.path.join(output_dir, f"opspilot_backup_{ts}.{ext}")
    with open(out_path, "wb") as f:
        f.write(encrypted)
    return out_path


def verify_isolated_restore(encrypted_backup_path: str) -> Dict[str, Any]:
    start = time.perf_counter()
    with open(encrypted_backup_path, "rb") as f:
        ciphertext = f.read()

    plaintext = _get_cipher().decrypt(ciphertext)

    with tempfile.TemporaryDirectory() as tmpdir:
        if encrypted_backup_path.endswith(".db.enc"):
            restored_db = os.path.join(tmpdir, "restored_verify.db")
            with open(restored_db, "wb") as f:
                f.write(plaintext)

            conn = sqlite3.connect(restored_db)
            try:
                integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
                if integrity != "ok":
                    raise RuntimeError(f"SQLite integrity_check failed: {integrity}")
                counts = {}
                for tbl in CRITICAL_TABLES:
                    row = conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()
                    counts[tbl] = int(row[0])
            finally:
                conn.close()

            elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
            return {
                "status": "VERIFIED",
                "backup_file": encrypted_backup_path,
                "integrity": integrity,
                "table_counts": counts,
                "restore_time_ms": elapsed_ms,
            }
        else:
            elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
            return {
                "status": "DECRYPTED_SQL_READY",
                "backup_file": encrypted_backup_path,
                "bytes": len(plaintext),
                "restore_time_ms": elapsed_ms,
            }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="OpsPilot Encrypted Backup & Isolated Restore Verification")
    parser.add_argument("--output-dir", default=os.path.join(PROJECT_ROOT, "backups"))
    parser.add_argument("--verify-restore", action="store_true")
    args = parser.parse_args()

    backup_file = create_encrypted_backup(args.output_dir)
    print(f"Encrypted backup created: {backup_file}")
    if args.verify_restore:
        result = verify_isolated_restore(backup_file)
        print(f"Isolated restore verification: {result}")

