"""SQLite Database Layer for GOJO Squad Web Platform."""

import os
import sqlite3
import hashlib
import hmac
import secrets
import json
from datetime import datetime, timedelta

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gojo.db")


def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 10000;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.row_factory = sqlite3.Row
    return conn


def hash_password(password: str, salt: str = None) -> str:
    if not salt:
        salt = secrets.token_hex(16)
    hashed = hashlib.sha256((salt + password).encode("utf-8")).hexdigest()
    return f"{salt}${hashed}"


def verify_password(password: str, stored_hash: str) -> bool:
    if not stored_hash:
        return False
    if "$" in stored_hash:
        salt, expected_hash = stored_hash.split("$", 1)
        actual_hash = hashlib.sha256((salt + password).encode("utf-8")).hexdigest()
        return hmac.compare_digest(actual_hash, expected_hash)
    # Legacy un-salted SHA256 fallback for existing credentials
    legacy_hash = hashlib.sha256(password.encode("utf-8")).hexdigest()
    return hmac.compare_digest(legacy_hash, stored_hash)


def init_db():
    conn = get_db()
    cursor = conn.cursor()

    # 1. Users Table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT 'client',
        tokens INTEGER NOT NULL DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """)

    # 2. Coupons Table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS coupons (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        code TEXT UNIQUE NOT NULL,
        points INTEGER NOT NULL,
        is_redeemed INTEGER NOT NULL DEFAULT 0,
        created_by_id INTEGER,
        redeemed_by_id INTEGER,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        redeemed_at TIMESTAMP
    )
    """)

    # 3. Squad Tasks Table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS squad_tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        region TEXT NOT NULL,
        guild_id TEXT NOT NULL,
        guild_name TEXT DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending',
        log_message TEXT DEFAULT '',
        accounts_json TEXT DEFAULT '[]',
        glory_start INTEGER DEFAULT 0,
        glory_current INTEGER DEFAULT 0,
        glory_gained INTEGER DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
    )
    """)

    # Default admin login: admin123 / admin123
    # Existing CODEXBHAI admin ko migrate karke nayi credentials par set karo.
    admin_pass = hash_password("admin123")
    cursor.execute("SELECT * FROM users WHERE username = 'admin123'")
    admin_row = cursor.fetchone()
    if admin_row:
        cursor.execute(
            "UPDATE users SET password_hash = ?, role = 'admin' WHERE id = ?",
            (admin_pass, admin_row["id"])
        )
    else:
        cursor.execute("SELECT * FROM users WHERE username = 'CODEXBHAI'")
        legacy_admin = cursor.fetchone()
        if legacy_admin:
            cursor.execute(
                "UPDATE users SET username = 'admin123', password_hash = ?, role = 'admin' WHERE id = ?",
                (admin_pass, legacy_admin["id"])
            )
        else:
            cursor.execute(
                "INSERT INTO users (username, password_hash, role, tokens) VALUES (?, ?, 'admin', 99999)",
                ("admin123", admin_pass)
            )

    # Ensure session columns exist
    try:
        cursor.execute("ALTER TABLE users ADD COLUMN session_token TEXT")
    except Exception:
        pass
    try:
        cursor.execute("ALTER TABLE users ADD COLUMN session_expires_at TIMESTAMP")
    except Exception:
        pass

    conn.commit()
    conn.close()


# User CRUD & Session Security
def create_user_session(user_id, days=7):
    conn = get_db()
    cursor = conn.cursor()
    token = secrets.token_hex(32)
    expires_at = (datetime.utcnow() + timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    cursor.execute("UPDATE users SET session_token = ?, session_expires_at = ? WHERE id = ?", (token, expires_at, user_id))
    conn.commit()
    conn.close()
    return token


def get_user_by_session_token(token):
    if not token or len(token) < 16:
        return None
    conn = get_db()
    cursor = conn.cursor()
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    cursor.execute("""
        SELECT id, username, role, tokens, created_at, session_expires_at 
        FROM users 
        WHERE session_token = ? AND (session_expires_at IS NULL OR session_expires_at > ?)
    """, (token.strip(), now))
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None


def invalidate_user_session(user_id):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("UPDATE users SET session_token = NULL, session_expires_at = NULL WHERE id = ?", (user_id,))
    conn.commit()
    conn.close()
    return True


def create_user(username, password, role="client", initial_tokens=0):
    conn = get_db()
    cursor = conn.cursor()
    pwd_hash = hash_password(password)
    try:
        cursor.execute(
            "INSERT INTO users (username, password_hash, role, tokens) VALUES (?, ?, ?, ?)",
            (username.strip(), pwd_hash, role, initial_tokens)
        )
        conn.commit()
        user_id = cursor.lastrowid
        conn.close()
        user = get_user_by_id(user_id)
        if user:
            user["session_token"] = create_user_session(user_id)
        return user
    except sqlite3.IntegrityError:
        conn.close()
        return None


def authenticate_user(username, password):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, username, role, tokens, password_hash, created_at FROM users WHERE username = ?",
        (username.strip(),)
    )
    user = cursor.fetchone()
    if not user:
        conn.close()
        return {"error": "not_found"}
    if not verify_password(password, user["password_hash"]):
        conn.close()
        return {"error": "invalid_password"}

    user_dict = dict(user)
    # Upgrade legacy un-salted hash to salted hash transparently
    if "$" not in user_dict["password_hash"]:
        upgraded = hash_password(password)
        cursor.execute("UPDATE users SET password_hash = ? WHERE id = ?", (upgraded, user_dict["id"]))
        conn.commit()

    conn.close()
    user_dict.pop("password_hash", None)
    session_token = create_user_session(user_dict["id"])
    user_dict["session_token"] = session_token
    return user_dict


def get_user_by_id(user_id):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT id, username, role, tokens, created_at FROM users WHERE id = ?", (user_id,))
    user = cursor.fetchone()
    conn.close()
    return dict(user) if user else None


def get_all_users():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT id, username, role, tokens, created_at FROM users ORDER BY id DESC")
    rows = [dict(r) for r in cursor.fetchall()]
    conn.close()
    return rows


def update_user_tokens(user_id, delta):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("UPDATE users SET tokens = MAX(0, tokens + ?) WHERE id = ?", (delta, user_id))
    conn.commit()
    conn.close()
    return get_user_by_id(user_id)


def delete_user(user_id):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM users WHERE id = ?", (user_id,))
    cursor.execute("DELETE FROM squad_tasks WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()
    return True


def set_user_tokens(user_id, exact_tokens):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("UPDATE users SET tokens = MAX(0, ?) WHERE id = ?", (int(exact_tokens), user_id))
    conn.commit()
    conn.close()
    return get_user_by_id(user_id)


def reset_user_password(user_id, new_password):
    conn = get_db()
    cursor = conn.cursor()
    pwd_hash = hash_password(new_password)
    cursor.execute("UPDATE users SET password_hash = ? WHERE id = ?", (pwd_hash, user_id))
    conn.commit()
    conn.close()
    return True


def reset_all_non_admin_tokens_to_zero():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("UPDATE users SET tokens = 0 WHERE role != 'admin'")
    conn.commit()
    conn.close()



# Coupon CRUD
def generate_coupon_code(prefix="GOJO"):
    rand_hex = secrets.token_hex(4).upper()
    return f"{prefix}-{rand_hex[:4]}-{rand_hex[4:]}"


def create_coupon(points, created_by_id=None, prefix="GOJO"):
    conn = get_db()
    cursor = conn.cursor()
    code = generate_coupon_code(prefix)
    cursor.execute(
        "INSERT INTO coupons (code, points, created_by_id) VALUES (?, ?, ?)",
        (code, points, created_by_id)
    )
    conn.commit()
    coupon_id = cursor.lastrowid
    cursor.execute("SELECT * FROM coupons WHERE id = ?", (coupon_id,))
    c = cursor.fetchone()
    conn.close()
    return dict(c)


def bulk_create_coupons(count, points_each, prefix="GOJO", created_by_id=None):
    created = []
    for _ in range(count):
        created.append(create_coupon(points_each, created_by_id, prefix))
    return created


def get_all_coupons():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT c.*, u.username as redeemed_by_username 
        FROM coupons c 
        LEFT JOIN users u ON c.redeemed_by_id = u.id 
        ORDER BY c.id DESC
    """)
    rows = [dict(r) for r in cursor.fetchall()]
    conn.close()
    return rows


def redeem_coupon_code(code, user_id):
    conn = get_db()
    cursor = conn.cursor()
    clean_code = code.strip().upper()
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")

    # Atomic conditional update prevents race conditions (Issue #24)
    cursor.execute(
        "UPDATE coupons SET is_redeemed = 1, redeemed_by_id = ?, redeemed_at = ? WHERE code = ? AND is_redeemed = 0",
        (user_id, now, clean_code)
    )
    if cursor.rowcount == 0:
        conn.close()
        return None, "Invalid or already redeemed coupon"

    cursor.execute("SELECT points FROM coupons WHERE code = ?", (clean_code,))
    row = cursor.fetchone()
    points = row["points"] if row else 0

    cursor.execute("UPDATE users SET tokens = tokens + ? WHERE id = ?", (points, user_id))
    conn.commit()
    conn.close()
    return points, "Successfully redeemed"


# Squad Tasks CRUD
def create_squad_task(user_id, region, guild_id, guild_name=""):
    clean_gid = "".join(filter(str.isdigit, str(guild_id)))
    if not clean_gid:
        raise ValueError("Target Guild ID must contain numeric digits")

    conn = get_db()
    cursor = conn.cursor()
    clean_name = guild_name.strip() if guild_name and guild_name.strip() else f"Guild #{clean_gid}"
    cursor.execute(
        "INSERT INTO squad_tasks (user_id, region, guild_id, guild_name, status, log_message) VALUES (?, ?, ?, ?, 'pending', 'Task created in queue')",
        (user_id, region.upper(), clean_gid, clean_name)
    )
    conn.commit()
    task_id = cursor.lastrowid
    cursor.execute("SELECT * FROM squad_tasks WHERE id = ?", (task_id,))
    row = cursor.fetchone()
    conn.close()
    return dict(row)


def update_squad_guild_name(task_id, guild_name):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("UPDATE squad_tasks SET guild_name = ? WHERE id = ?", (guild_name.strip(), task_id))
    conn.commit()
    cursor.execute("SELECT * FROM squad_tasks WHERE id = ?", (task_id,))
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None


def update_squad_task(task_id, **kwargs):
    conn = get_db()
    cursor = conn.cursor()
    fields = []
    values = []
    for k, v in kwargs.items():
        fields.append(f"{k} = ?")
        values.append(v)
    values.append(datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"))
    values.append(task_id)
    query = f"UPDATE squad_tasks SET {', '.join(fields)}, updated_at = ? WHERE id = ?"
    cursor.execute(query, tuple(values))
    conn.commit()
    cursor.execute("SELECT * FROM squad_tasks WHERE id = ?", (task_id,))
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None


def get_user_squad_tasks(user_id):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM squad_tasks WHERE user_id = ? ORDER BY id DESC LIMIT 50", (user_id,))
    rows = [dict(r) for r in cursor.fetchall()]
    conn.close()
    return rows


def get_all_active_squad_tasks():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT st.*, u.username FROM squad_tasks st JOIN users u ON st.user_id = u.id WHERE st.status NOT IN ('completed', 'failed') ORDER BY st.id DESC")
    rows = [dict(r) for r in cursor.fetchall()]
    conn.close()
    return rows


def get_squad_task(task_id):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM squad_tasks WHERE id = ?", (task_id,))
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None


def delete_squad_task(task_id):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM squad_tasks WHERE id = ?", (task_id,))
    conn.commit()
    conn.close()
    return True


def delete_failed_squad_tasks(user_id):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM squad_tasks WHERE user_id = ? AND status = 'failed'", (user_id,))
    conn.commit()
    conn.close()
    return True


def get_user_task_history(user_id):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM squad_tasks WHERE user_id = ? ORDER BY id DESC LIMIT 50", (user_id,))
    rows = cursor.fetchall()
    conn.close()
    return [dict(r) for r in rows]


# Auto-initialize DB on module import
init_db()
