import sqlite3

from db.schema import DATA_DIR, DB_PATH, get_db, init_db, utc_now
from security import hash_password


def bump_sync_version(name: str) -> None:
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO sync_versions (name, version) VALUES (?, 2)
            ON CONFLICT(name) DO UPDATE SET version = version + 1
            """,
            (name,),
        )


def get_sync_versions() -> dict[str, int]:
    with get_db() as conn:
        rows = conn.execute("SELECT name, version FROM sync_versions").fetchall()
        return {str(r["name"]): int(r["version"]) for r in rows}


def get_admin_config() -> sqlite3.Row | None:
    with get_db() as conn:
        return conn.execute("SELECT * FROM admin_config WHERE id = 1").fetchone()


def get_session_version() -> int:
    with get_db() as conn:
        row = conn.execute("SELECT session_version FROM admin_config WHERE id = 1").fetchone()
        return int(row["session_version"]) if row else 1


def update_admin_password(new_password: str) -> int:
    salt, pw_hash = hash_password(new_password)
    with get_db() as conn:
        conn.execute(
            """
            UPDATE admin_config
            SET password_salt = ?, password_hash = ?, must_change_password = 0,
                session_version = session_version + 1, updated_at = ?
            WHERE id = 1
            """,
            (salt, pw_hash, utc_now()),
        )
        conn.execute("UPDATE sync_versions SET version = version + 1 WHERE name = 'session'")
        row = conn.execute("SELECT session_version FROM admin_config WHERE id = 1").fetchone()
        return int(row["session_version"]) if row else 1


def revoke_all_sessions() -> int:
    with get_db() as conn:
        conn.execute(
            "UPDATE admin_config SET session_version = session_version + 1, updated_at = ? WHERE id = 1",
            (utc_now(),),
        )
        conn.execute("UPDATE sync_versions SET version = version + 1 WHERE name = 'session'")
        row = conn.execute("SELECT session_version FROM admin_config WHERE id = 1").fetchone()
        return int(row["session_version"]) if row else 1


def update_default_system_prompt(prompt: str) -> None:
    with get_db() as conn:
        conn.execute(
            "UPDATE admin_config SET default_system_prompt = ?, updated_at = ? WHERE id = 1",
            (prompt, utc_now()),
        )


def get_global_api_limits() -> dict:
    with get_db() as conn:
        r = conn.execute(
            """
            SELECT global_key_limit_max, global_ip_limit_max, global_window_sec, global_ip_cooldown_sec
            FROM admin_config WHERE id = 1
            """
        ).fetchone()
        if not r:
            return {"key_limit_max": 0, "ip_limit_max": 0, "window_sec": 60, "ip_cooldown_sec": 0.0}
        return {
            "key_limit_max": int(r["global_key_limit_max"]),
            "ip_limit_max": int(r["global_ip_limit_max"]),
            "window_sec": max(1, int(r["global_window_sec"])),
            "ip_cooldown_sec": float(r["global_ip_cooldown_sec"]),
        }


def update_global_api_limits(key_limit_max: int, ip_limit_max: int, window_sec: int, ip_cooldown_sec: float) -> None:
    with get_db() as conn:
        conn.execute(
            """
            UPDATE admin_config
            SET global_key_limit_max = ?, global_ip_limit_max = ?, global_window_sec = ?, global_ip_cooldown_sec = ?, updated_at = ?
            WHERE id = 1
            """,
            (key_limit_max, ip_limit_max, window_sec, ip_cooldown_sec, utc_now()),
        )
        conn.execute("UPDATE sync_versions SET version = version + 1 WHERE name = 'limits'")


def get_custom_domain_config() -> dict:
    with get_db() as conn:
        r = conn.execute(
            """
            SELECT custom_domain_enabled, custom_domain, custom_domain_mode, custom_domain_email, proxy_trust_mode
            FROM admin_config WHERE id = 1
            """
        ).fetchone()
        if not r:
            return {"enabled": False, "domain": "", "mode": "caddy", "email": "", "proxy_trust_mode": "auto"}
        return {
            "enabled": bool(r["custom_domain_enabled"]),
            "domain": str(r["custom_domain"] or ""),
            "mode": str(r["custom_domain_mode"] or "caddy"),
            "email": str(r["custom_domain_email"] or ""),
            "proxy_trust_mode": str(r["proxy_trust_mode"] or "auto"),
        }


def update_custom_domain_config(
    enabled: bool,
    domain: str,
    mode: str,
    email: str,
    proxy_trust_mode: str,
) -> None:
    with get_db() as conn:
        conn.execute(
            """
            UPDATE admin_config
            SET custom_domain_enabled = ?, custom_domain = ?, custom_domain_mode = ?,
                custom_domain_email = ?, proxy_trust_mode = ?, updated_at = ?
            WHERE id = 1
            """,
            (int(enabled), domain, mode, email, proxy_trust_mode, utc_now()),
        )
        conn.execute("UPDATE sync_versions SET version = version + 1 WHERE name = 'domain'")


def list_prompt_presets() -> list[dict]:
    with get_db() as conn:
        rows = conn.execute("SELECT id, name, system_prompt, created_at FROM prompt_presets ORDER BY name ASC").fetchall()
        return [dict(r) for r in rows]


def create_prompt_preset(name: str, system_prompt: str) -> int:
    with get_db() as conn:
        cursor = conn.execute(
            """
            INSERT INTO prompt_presets (name, system_prompt, created_at) VALUES (?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET system_prompt = excluded.system_prompt
            """,
            (name, system_prompt, utc_now()),
        )
        row = conn.execute("SELECT id FROM prompt_presets WHERE name = ?", (name,)).fetchone()
        return int(row["id"]) if row else int(cursor.lastrowid)


def delete_prompt_preset(preset_id: int) -> bool:
    with get_db() as conn:
        cursor = conn.execute("DELETE FROM prompt_presets WHERE id = ?", (preset_id,))
        return cursor.rowcount > 0


def export_safe_backup() -> dict:
    with get_db() as conn:
        cfg = conn.execute(
            """
            SELECT default_system_prompt, global_key_limit_max, global_ip_limit_max,
                   global_window_sec, global_ip_cooldown_sec,
                   custom_domain_enabled, custom_domain, custom_domain_mode,
                   custom_domain_email, proxy_trust_mode, updated_at
            FROM admin_config WHERE id = 1
            """
        ).fetchone()
        presets = conn.execute("SELECT name, system_prompt, created_at FROM prompt_presets ORDER BY id ASC").fetchall()
        keys_meta = conn.execute(
            """
            SELECT id, name, key_prefix, allowed_model, rate_limit_max, rate_limit_window_sec,
                   ip_limit_max, ip_cooldown_sec, bypass_global, daily_request_limit,
                   daily_token_limit, ip_allowlist, expires_at, is_active,
                   total_requests, total_prompt_tokens, total_completion_tokens, created_at, last_used_at
            FROM api_keys ORDER BY id ASC
            """
        ).fetchall()
        convs = conn.execute("SELECT id, title, model, system_prompt, created_at, updated_at FROM conversations ORDER BY id ASC").fetchall()
        msgs = conn.execute(
            "SELECT id, conversation_id, role, content, attachment_name, created_at FROM chat_messages ORDER BY id ASC"
        ).fetchall()
        return {
            "exported_at": utc_now(),
            "settings": dict(cfg) if cfg else {},
            "prompt_presets": [dict(r) for r in presets],
            "api_keys_metadata": [dict(r) for r in keys_meta],
            "conversations": [dict(r) for r in convs],
            "chat_messages": [dict(r) for r in msgs],
        }


__all__ = [
    "DATA_DIR",
    "DB_PATH",
    "bump_sync_version",
    "create_prompt_preset",
    "delete_prompt_preset",
    "export_safe_backup",
    "get_admin_config",
    "get_custom_domain_config",
    "get_db",
    "get_global_api_limits",
    "get_session_version",
    "get_sync_versions",
    "init_db",
    "list_prompt_presets",
    "revoke_all_sessions",
    "update_admin_password",
    "update_custom_domain_config",
    "update_default_system_prompt",
    "update_global_api_limits",
    "utc_now",
]
