import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import config
from security import hash_password, validate_custom_domain, validate_optional_email

DATA_DIR = config.DATA_DIR
DB_PATH = config.DB_PATH

ALLOWED_TABLES = frozenset({"admin_config", "api_keys", "conversations", "chat_messages", "request_logs"})

DEFAULT_PRESETS = [
    ("General Bengali Assistant", "Answer clearly and concisely in natural Bengali unless the user writes in English."),
    ("Senior Code Architect", "You are a senior software architect. Provide secure, clean, production-grade code with concise technical explanations."),
    ("Document Analyst", "Analyze the provided text, PDF, or image carefully. Cite exact details and summarize key points cleanly."),
]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _resolve_db_path() -> Path:
    env_dir = os.environ.get("DATA_DIR")
    if env_dir:
        return Path(env_dir) / "panel.db"
    return config.DB_PATH


@contextmanager
def get_db():
    db_path = _resolve_db_path()
    conn = sqlite3.connect(db_path, timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=30000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    if table not in ALLOWED_TABLES:
        raise ValueError(f"Unsupported migration table: {table}")
    cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


def _parse_nonneg_int_env(name: str, default: int = 0) -> int:
    raw = os.environ.get(name, str(default)).strip()
    try:
        return max(0, int(raw))
    except ValueError:
        return default


def init_db(default_password: str) -> None:
    db_path = _resolve_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with get_db() as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS admin_config (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                password_salt TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                must_change_password INTEGER NOT NULL DEFAULT 1,
                session_version INTEGER NOT NULL DEFAULT 1,
                default_system_prompt TEXT NOT NULL DEFAULT '',
                global_key_limit_max INTEGER NOT NULL DEFAULT 0,
                global_ip_limit_max INTEGER NOT NULL DEFAULT 0,
                global_window_sec INTEGER NOT NULL DEFAULT 60,
                global_ip_cooldown_sec REAL NOT NULL DEFAULT 0,
                custom_domain_enabled INTEGER NOT NULL DEFAULT 0,
                custom_domain TEXT NOT NULL DEFAULT '',
                custom_domain_mode TEXT NOT NULL DEFAULT 'caddy',
                custom_domain_email TEXT NOT NULL DEFAULT '',
                proxy_trust_mode TEXT NOT NULL DEFAULT 'auto',
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute("CREATE TABLE IF NOT EXISTS sync_versions (name TEXT PRIMARY KEY, version INTEGER NOT NULL DEFAULT 1)")
        for key_name in ("keys", "limits", "session", "domain"):
            conn.execute("INSERT OR IGNORE INTO sync_versions (name, version) VALUES (?, 1)", (key_name,))

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS api_keys (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                key_prefix TEXT NOT NULL,
                key_hash TEXT NOT NULL UNIQUE,
                allowed_model TEXT NOT NULL DEFAULT '*',
                rate_limit_max INTEGER NOT NULL DEFAULT 0,
                rate_limit_window_sec INTEGER NOT NULL DEFAULT 60,
                ip_limit_max INTEGER NOT NULL DEFAULT 0,
                ip_cooldown_sec REAL NOT NULL DEFAULT 0,
                bypass_global INTEGER NOT NULL DEFAULT 0,
                daily_request_limit INTEGER NOT NULL DEFAULT 0,
                daily_token_limit INTEGER NOT NULL DEFAULT 0,
                ip_allowlist TEXT NOT NULL DEFAULT '',
                expires_at TEXT DEFAULT NULL,
                is_active INTEGER NOT NULL DEFAULT 1,
                total_requests INTEGER NOT NULL DEFAULT 0,
                total_prompt_tokens INTEGER NOT NULL DEFAULT 0,
                total_completion_tokens INTEGER NOT NULL DEFAULT 0,
                daily_usage_date TEXT NOT NULL DEFAULT '',
                daily_requests INTEGER NOT NULL DEFAULT 0,
                daily_tokens INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                last_used_at TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS request_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                api_key_id INTEGER,
                key_name TEXT NOT NULL,
                key_prefix TEXT NOT NULL,
                client_ip TEXT NOT NULL,
                endpoint TEXT NOT NULL,
                model TEXT NOT NULL,
                status_code INTEGER NOT NULL,
                latency_ms INTEGER NOT NULL,
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                completion_tokens INTEGER NOT NULL DEFAULT 0,
                total_tokens INTEGER NOT NULL DEFAULT 0,
                is_stream INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_request_logs_created ON request_logs(created_at DESC, id DESC);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_request_logs_key ON request_logs(api_key_id, id DESC);")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS prompt_presets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                system_prompt TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                model TEXT NOT NULL,
                system_prompt TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id INTEGER NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
                content TEXT NOT NULL,
                attachment_name TEXT DEFAULT NULL,
                attachment_context TEXT DEFAULT NULL,
                attachment_stored_name TEXT DEFAULT NULL,
                attachment_mime TEXT DEFAULT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_chat_messages_conv ON chat_messages(conversation_id, id);")
        conn.execute("CREATE TABLE IF NOT EXISTS login_attempts (ip TEXT PRIMARY KEY, failures_json TEXT NOT NULL DEFAULT '[]', blocked_until REAL NOT NULL DEFAULT 0)")
        conn.execute("CREATE TABLE IF NOT EXISTS rate_limit_hits (id INTEGER PRIMARY KEY AUTOINCREMENT, bucket_key TEXT NOT NULL, ts REAL NOT NULL)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_rl_hits_bucket_ts ON rate_limit_hits(bucket_key, ts);")
        conn.execute("CREATE TABLE IF NOT EXISTS rate_limit_cooldowns (bucket_key TEXT PRIMARY KEY, last_ts REAL NOT NULL)")

        for col, ddl in [
            ("session_version", "session_version INTEGER NOT NULL DEFAULT 1"),
            ("default_system_prompt", "default_system_prompt TEXT NOT NULL DEFAULT ''"),
            ("global_key_limit_max", "global_key_limit_max INTEGER NOT NULL DEFAULT 0"),
            ("global_ip_limit_max", "global_ip_limit_max INTEGER NOT NULL DEFAULT 0"),
            ("global_window_sec", "global_window_sec INTEGER NOT NULL DEFAULT 60"),
            ("global_ip_cooldown_sec", "global_ip_cooldown_sec REAL NOT NULL DEFAULT 0"),
            ("custom_domain_enabled", "custom_domain_enabled INTEGER NOT NULL DEFAULT 0"),
            ("custom_domain", "custom_domain TEXT NOT NULL DEFAULT ''"),
            ("custom_domain_mode", "custom_domain_mode TEXT NOT NULL DEFAULT 'caddy'"),
            ("custom_domain_email", "custom_domain_email TEXT NOT NULL DEFAULT ''"),
            ("proxy_trust_mode", "proxy_trust_mode TEXT NOT NULL DEFAULT 'auto'"),
        ]:
            _ensure_column(conn, "admin_config", col, ddl)

        for col, ddl in [
            ("rate_limit_max", "rate_limit_max INTEGER NOT NULL DEFAULT 0"),
            ("rate_limit_window_sec", "rate_limit_window_sec INTEGER NOT NULL DEFAULT 60"),
            ("ip_limit_max", "ip_limit_max INTEGER NOT NULL DEFAULT 0"),
            ("ip_cooldown_sec", "ip_cooldown_sec REAL NOT NULL DEFAULT 0"),
            ("bypass_global", "bypass_global INTEGER NOT NULL DEFAULT 0"),
            ("daily_request_limit", "daily_request_limit INTEGER NOT NULL DEFAULT 0"),
            ("daily_token_limit", "daily_token_limit INTEGER NOT NULL DEFAULT 0"),
            ("ip_allowlist", "ip_allowlist TEXT NOT NULL DEFAULT ''"),
            ("expires_at", "expires_at TEXT DEFAULT NULL"),
            ("total_requests", "total_requests INTEGER NOT NULL DEFAULT 0"),
            ("total_prompt_tokens", "total_prompt_tokens INTEGER NOT NULL DEFAULT 0"),
            ("total_completion_tokens", "total_completion_tokens INTEGER NOT NULL DEFAULT 0"),
            ("daily_usage_date", "daily_usage_date TEXT NOT NULL DEFAULT ''"),
            ("daily_requests", "daily_requests INTEGER NOT NULL DEFAULT 0"),
            ("daily_tokens", "daily_tokens INTEGER NOT NULL DEFAULT 0"),
        ]:
            _ensure_column(conn, "api_keys", col, ddl)

        for col, ddl in [
            ("attachment_name", "attachment_name TEXT DEFAULT NULL"),
            ("attachment_context", "attachment_context TEXT DEFAULT NULL"),
            ("attachment_stored_name", "attachment_stored_name TEXT DEFAULT NULL"),
            ("attachment_mime", "attachment_mime TEXT DEFAULT NULL"),
        ]:
            _ensure_column(conn, "chat_messages", col, ddl)

        row = conn.execute("SELECT id FROM admin_config WHERE id = 1").fetchone()
        if row is None:
            if not default_password:
                raise RuntimeError("DEFAULT_ADMIN_PASSWORD must be set for initial setup.")
            salt, pw_hash = hash_password(default_password)
            init_key_limit = _parse_nonneg_int_env("API_KEY_RATE_LIMIT", 0)
            init_ip_limit = _parse_nonneg_int_env("API_IP_RATE_LIMIT", 0)

            env_cd_enabled = 1 if config.CUSTOM_DOMAIN_ENABLED_ENV else 0
            env_cd_domain = ""
            env_cd_email = ""
            if config.CUSTOM_DOMAIN_ENV:
                try:
                    env_cd_domain = validate_custom_domain(config.CUSTOM_DOMAIN_ENV)
                except ValueError:
                    env_cd_enabled = 0
            if not env_cd_domain:
                env_cd_enabled = 0
            if config.CUSTOM_DOMAIN_EMAIL_ENV:
                try:
                    env_cd_email = validate_optional_email(config.CUSTOM_DOMAIN_EMAIL_ENV)
                except ValueError:
                    env_cd_email = ""
            env_cd_mode = config.CUSTOM_DOMAIN_MODE_ENV if config.CUSTOM_DOMAIN_MODE_ENV in {"caddy", "external"} else "caddy"
            env_trust = config.PROXY_TRUST_MODE if config.PROXY_TRUST_MODE in {"auto", "cloudflare", "reverse_proxy", "none"} else "auto"

            conn.execute(
                """
                INSERT INTO admin_config (
                    id, password_salt, password_hash, must_change_password, session_version,
                    default_system_prompt, global_key_limit_max, global_ip_limit_max,
                    global_window_sec, global_ip_cooldown_sec,
                    custom_domain_enabled, custom_domain, custom_domain_mode, custom_domain_email,
                    proxy_trust_mode, updated_at
                )
                VALUES (1, ?, ?, 1, 1, '', ?, ?, 60, 0, ?, ?, ?, ?, ?, ?)
                """,
                (salt, pw_hash, init_key_limit, init_ip_limit, env_cd_enabled, env_cd_domain, env_cd_mode, env_cd_email, env_trust, utc_now()),
            )
            now = utc_now()
            for pname, pprompt in DEFAULT_PRESETS:
                conn.execute("INSERT OR IGNORE INTO prompt_presets (name, system_prompt, created_at) VALUES (?, ?, ?)", (pname, pprompt, now))
