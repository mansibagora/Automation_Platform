import sqlite3
import os
import hashlib
import hmac
from datetime import datetime, timezone
from config import settings

DB_FILE = os.path.join(os.path.dirname(__file__), settings.portal_db_path)

PBKDF2_ITERATIONS = 600_000

# Pre-computed salted PBKDF2-HMAC-SHA256 hashes for initial bootstrap accounts (no plaintext credentials stored)
_INITIAL_USERS = [
    (
        "mansi.bagora@matthey.com",
        "mansi.bagora@matthey.com",
        "Mansi Bagora",
        "admin",
        "pbkdf2_sha256$600000$e5cd6a71ab9f586c38d99579b06356d3$1c5fd59d8550decedb3bee0514017cdd220a093db3d2416834350cf06dde4c7d",
        1,
    ),
    (
        "arghya.singhroy@matthey.com",
        "arghya.singhroy@matthey.com",
        "Arghya Singhroy",
        "admin",
        "pbkdf2_sha256$600000$11726090f04ba365e20f4b91026d2691$2b265cb7f2e353cc241c6ebeed54b272075e57d733f0e811949496c52412a00e",
        1,
    ),
]

_LEGACY_SEED_USERS = [
    (
        "engineer_user",
        "engineer_user@portal.local",
        "DevOps Engineer",
        "requester",
        "pbkdf2_sha256$600000$e491161c0f82db7aa7e905cf38a598ff$43cea769205b057c6f53700ae8af74d281e8b0bb520f413164b10466897d167a",
        0,
    ),
    (
        "approver_user",
        "approver_user@portal.local",
        "Infrastructure Lead",
        "approver",
        "pbkdf2_sha256$600000$692793bbc7559fed105623fa4eff637f$fd66e058e63fb105cc589260cbac35d01b8643cad7560de9979174a76b209e40",
        0,
    ),
    (
        "admin_user",
        "admin_user@portal.local",
        "Portal Admin",
        "admin",
        "pbkdf2_sha256$600000$5646ac412036e4e446b6024bf59e9f0d$e8e9a4b821a6827feaba0b618777ab789e49f01b4ff1564e3373c7ac6da88b4b",
        0,
    ),
]


def hash_password(password: str) -> str:
    salt = os.urandom(16).hex()
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), PBKDF2_ITERATIONS).hex()
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt}${dk}"


def verify_password(password: str, stored_hash: str) -> bool:
    if not stored_hash or not stored_hash.startswith("pbkdf2_sha256$"):
        return False
    try:
        _, iter_str, salt_hex, hash_hex = stored_hash.split("$", 3)
        iterations = int(iter_str)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), iterations).hex()
        return hmac.compare_digest(dk, hash_hex)
    except Exception:
        return False


def get_db():
    db_file = os.path.join(os.path.dirname(__file__), settings.portal_db_path)
    conn = sqlite3.connect(db_file, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    cursor = conn.cursor()

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS users (
        username TEXT PRIMARY KEY,
        email TEXT UNIQUE,
        name TEXT NOT NULL,
        role TEXT NOT NULL,
        password_hash TEXT NOT NULL,
        must_change_password INTEGER NOT NULL DEFAULT 0,
        is_active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT
    );
    """)

    # Safely migrate existing users table if upgrading from older schema
    cursor.execute("PRAGMA table_info(users);")
    existing_cols = {row[1] for row in cursor.fetchall()}
    if "email" not in existing_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN email TEXT;")
        cursor.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email ON users(email);")
    if "must_change_password" not in existing_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0;")
    if "is_active" not in existing_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1;")
    if "created_at" not in existing_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN created_at TEXT;")

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS sessions (
        token_id TEXT PRIMARY KEY,
        username TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        revoked INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        FOREIGN KEY (username) REFERENCES users(username)
    );
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS automation_requests (
        id TEXT PRIMARY KEY,
        automation_id TEXT NOT NULL,
        automation_name TEXT NOT NULL,
        category TEXT NOT NULL,
        os TEXT NOT NULL,
        action TEXT NOT NULL,
        sid TEXT NOT NULL,
        parameters_json TEXT NOT NULL,
        status TEXT NOT NULL,
        requested_by TEXT NOT NULL,
        requested_at TEXT NOT NULL,
        reviewed_by TEXT,
        reviewed_at TEXT,
        review_comment TEXT,
        execution_id TEXT
    );
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS executions (
        id TEXT PRIMARY KEY,
        request_id TEXT NOT NULL,
        automation_id TEXT NOT NULL,
        workflow_file TEXT NOT NULL,
        git_ref TEXT NOT NULL,
        status TEXT NOT NULL,
        github_run_id TEXT,
        github_run_url TEXT,
        dispatched_at TEXT NOT NULL,
        completed_at TEXT,
        log_summary TEXT,
        FOREIGN KEY (request_id) REFERENCES automation_requests(id)
    );
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS audit_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        request_id TEXT,
        user TEXT NOT NULL,
        action TEXT NOT NULL,
        details TEXT,
        timestamp TEXT NOT NULL
    );
    """)

    now_iso = datetime.now(timezone.utc).isoformat()

    # Seed initial high-privilege admin accounts idempotently
    for username, email, name, role, pw_hash, must_change in _INITIAL_USERS:
        cursor.execute(
            """INSERT OR IGNORE INTO users
               (username, email, name, role, password_hash, must_change_password, is_active, created_at)
               VALUES (?, ?, ?, ?, ?, ?, 1, ?)""",
            (username, email, name, role, pw_hash, must_change, now_iso)
        )

    # Seed standard role accounts if not present, and ensure legacy plaintext rows are upgraded to hashed passwords
    for username, email, name, role, pw_hash, must_change in _LEGACY_SEED_USERS:
        cursor.execute("SELECT password_hash, email FROM users WHERE username = ?", (username,))
        row = cursor.fetchone()
        if not row:
            cursor.execute(
                """INSERT OR IGNORE INTO users
                   (username, email, name, role, password_hash, must_change_password, is_active, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, 1, ?)""",
                (username, email, name, role, pw_hash, must_change, now_iso)
            )
        else:
            if row["password_hash"] and not row["password_hash"].startswith("pbkdf2_sha256$"):
                cursor.execute(
                    "UPDATE users SET password_hash = ?, email = COALESCE(email, ?) WHERE username = ?",
                    (pw_hash, email, username)
                )

    conn.commit()
    conn.close()


def log_audit(request_id: str | None, user: str, action: str, details: str = ""):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO audit_logs (request_id, user, action, details, timestamp) VALUES (?, ?, ?, ?, ?)",
        (request_id, user, action, details, datetime.now(timezone.utc).isoformat())
    )
    conn.commit()
    conn.close()
