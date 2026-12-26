import sqlite3
from datetime import datetime, timezone

import config
from db.core import get_db, utc_now


def _today_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def create_api_key_record(
    name: str,
    key_prefix: str,
    key_hash: str,
    allowed_model: str,
    rate_limit_max: int = 0,
    rate_limit_window_sec: int = 60,
    ip_limit_max: int = 0,
    ip_cooldown_sec: float = 0.0,
    bypass_global: bool = False,
    daily_request_limit: int = 0,
    daily_token_limit: int = 0,
    ip_allowlist: str = "",
    expires_at: str | None = None,
) -> int:
    with get_db() as conn:
        cursor = conn.execute(
            """
            INSERT INTO api_keys (
                name, key_prefix, key_hash, allowed_model,
                rate_limit_max, rate_limit_window_sec, ip_limit_max, ip_cooldown_sec, bypass_global,
                daily_request_limit, daily_token_limit, ip_allowlist, expires_at,
                is_active, total_requests, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, ?)
            """,
            (
                name,
                key_prefix,
                key_hash,
                allowed_model,
                rate_limit_max,
                rate_limit_window_sec,
                ip_limit_max,
                ip_cooldown_sec,
                int(bypass_global),
                daily_request_limit,
                daily_token_limit,
                ip_allowlist,
                expires_at,
                utc_now(),
            ),
        )
        conn.execute("UPDATE sync_versions SET version = version + 1 WHERE name = 'keys'")
        return int(cursor.lastrowid)


def update_api_key_limits(
    key_id: int,
    allowed_model: str,
    rate_limit_max: int,
    rate_limit_window_sec: int,
    ip_limit_max: int,
    ip_cooldown_sec: float,
    bypass_global: bool,
    daily_request_limit: int = 0,
    daily_token_limit: int = 0,
    ip_allowlist: str = "",
    expires_at: str | None = None,
) -> bool:
    with get_db() as conn:
        cursor = conn.execute(
            """
            UPDATE api_keys
            SET allowed_model = ?, rate_limit_max = ?, rate_limit_window_sec = ?,
                ip_limit_max = ?, ip_cooldown_sec = ?, bypass_global = ?,
                daily_request_limit = ?, daily_token_limit = ?, ip_allowlist = ?, expires_at = ?
            WHERE id = ?
            """,
            (
                allowed_model,
                rate_limit_max,
                rate_limit_window_sec,
                ip_limit_max,
                ip_cooldown_sec,
                int(bypass_global),
                daily_request_limit,
                daily_token_limit,
                ip_allowlist,
                expires_at,
                key_id,
            ),
        )
        if cursor.rowcount > 0:
            conn.execute("UPDATE sync_versions SET version = version + 1 WHERE name = 'keys'")
        return cursor.rowcount > 0


def rotate_api_key_secret(key_id: int, key_prefix: str, key_hash: str) -> bool:
    with get_db() as conn:
        cursor = conn.execute(
            "UPDATE api_keys SET key_prefix = ?, key_hash = ? WHERE id = ?",
            (key_prefix, key_hash, key_id),
        )
        if cursor.rowcount > 0:
            conn.execute("UPDATE sync_versions SET version = version + 1 WHERE name = 'keys'")
        return cursor.rowcount > 0


def list_api_keys() -> list[dict]:
    today = _today_utc()
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT id, name, key_prefix, allowed_model,
                   rate_limit_max, rate_limit_window_sec, ip_limit_max, ip_cooldown_sec, bypass_global,
                   daily_request_limit, daily_token_limit, ip_allowlist, expires_at,
                   is_active, total_requests, total_prompt_tokens, total_completion_tokens,
                   CASE WHEN daily_usage_date = ? THEN daily_requests ELSE 0 END AS daily_requests,
                   CASE WHEN daily_usage_date = ? THEN daily_tokens ELSE 0 END AS daily_tokens,
                   created_at, last_used_at
            FROM api_keys
            ORDER BY id DESC
            """,
            (today, today),
        ).fetchall()
        return [dict(r) for r in rows]


def get_active_key_by_hash(key_hash: str) -> sqlite3.Row | None:
    with get_db() as conn:
        return conn.execute("SELECT * FROM api_keys WHERE key_hash = ? AND is_active = 1", (key_hash,)).fetchone()


def toggle_api_key(key_id: int) -> int | None:
    with get_db() as conn:
        row = conn.execute("SELECT is_active FROM api_keys WHERE id = ?", (key_id,)).fetchone()
        if not row:
            return None
        new_state = 0 if row["is_active"] else 1
        conn.execute("UPDATE api_keys SET is_active = ? WHERE id = ?", (new_state, key_id))
        conn.execute("UPDATE sync_versions SET version = version + 1 WHERE name = 'keys'")
        return new_state


def check_and_increment_daily_request(key_id: int, daily_req_limit: int, daily_tok_limit: int) -> tuple[bool, str]:
    today = _today_utc()
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE;")
        row = conn.execute(
            "SELECT daily_usage_date, daily_requests, daily_tokens FROM api_keys WHERE id = ?",
            (key_id,),
        ).fetchone()
        if not row:
            return False, "API key not found"
        cur_reqs = int(row["daily_requests"]) if row["daily_usage_date"] == today else 0
        cur_toks = int(row["daily_tokens"]) if row["daily_usage_date"] == today else 0
        if daily_req_limit > 0 and cur_reqs >= daily_req_limit:
            return False, f"Daily request quota exceeded ({daily_req_limit}/day)."
        if daily_tok_limit > 0 and cur_toks >= daily_tok_limit:
            return False, f"Daily token quota exceeded ({daily_tok_limit}/day)."
        conn.execute(
            """
            UPDATE api_keys
            SET daily_usage_date = ?,
                daily_requests = ?,
                daily_tokens = ?
            WHERE id = ?
            """,
            (today, cur_reqs + 1, cur_toks, key_id),
        )
        return True, ""


def flush_api_key_usage_batch(updates: list[tuple[int, int, int, int, str, int]]) -> None:
    if not updates:
        return
    today = _today_utc()
    with get_db() as conn:
        for req_inc, prompt_inc, comp_inc, daily_req_inc, last_ts, kid in updates:
            tok_inc = prompt_inc + comp_inc
            conn.execute(
                """
                UPDATE api_keys
                SET total_requests = total_requests + ?,
                    total_prompt_tokens = total_prompt_tokens + ?,
                    total_completion_tokens = total_completion_tokens + ?,
                    daily_requests = CASE WHEN daily_usage_date = ? THEN daily_requests + ? ELSE ? END,
                    daily_tokens = CASE WHEN daily_usage_date = ? THEN daily_tokens + ? ELSE ? END,
                    daily_usage_date = ?,
                    last_used_at = ?
                WHERE id = ?
                """,
                (
                    req_inc,
                    prompt_inc,
                    comp_inc,
                    today,
                    daily_req_inc,
                    daily_req_inc,
                    today,
                    tok_inc,
                    tok_inc,
                    today,
                    last_ts,
                    kid,
                ),
            )


def delete_api_key(key_id: int) -> bool:
    with get_db() as conn:
        cursor = conn.execute("DELETE FROM api_keys WHERE id = ?", (key_id,))
        if cursor.rowcount > 0:
            conn.execute("UPDATE sync_versions SET version = version + 1 WHERE name = 'keys'")
        return cursor.rowcount > 0


def insert_request_log_batch(rows: list[tuple]) -> None:
    if not rows:
        return
    with get_db() as conn:
        conn.executemany(
            """
            INSERT INTO request_logs (
                api_key_id, key_name, key_prefix, client_ip, endpoint, model,
                status_code, latency_ms, prompt_tokens, completion_tokens, total_tokens,
                is_stream, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )


def prune_old_request_logs(max_rows: int = config.MAX_AUDIT_LOG_ROWS) -> None:
    with get_db() as conn:
        conn.execute(
            """
            DELETE FROM request_logs
            WHERE id NOT IN (SELECT id FROM request_logs ORDER BY id DESC LIMIT ?)
            """,
            (max_rows,),
        )


def list_request_logs(
    limit: int = 100,
    offset: int = 0,
    status_filter: str = "",
    model_filter: str = "",
    key_id: int | None = None,
) -> dict:
    clauses: list[str] = []
    params: list[object] = []
    if status_filter == "error":
        clauses.append("status_code >= 400")
    elif status_filter == "ok":
        clauses.append("status_code < 400")
    if model_filter.strip():
        clauses.append("model LIKE ?")
        params.append(f"%{model_filter.strip()}%")
    if key_id is not None:
        clauses.append("api_key_id = ?")
        params.append(key_id)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with get_db() as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM request_logs {where_sql}", params).fetchone()[0]
        rows = conn.execute(
            f"""
            SELECT id, api_key_id, key_name, key_prefix, client_ip, endpoint, model,
                   status_code, latency_ms, prompt_tokens, completion_tokens, total_tokens,
                   is_stream, created_at
            FROM request_logs
            {where_sql}
            ORDER BY id DESC
            LIMIT ? OFFSET ?
            """,
            [*params, limit, offset],
        ).fetchall()
        return {"total": int(total), "logs": [dict(r) for r in rows]}


def get_usage_analytics(days: int = 7) -> dict:
    with get_db() as conn:
        daily_rows = conn.execute(
            """
            SELECT substr(created_at, 1, 10) AS day,
                   COUNT(*) AS requests,
                   SUM(CASE WHEN status_code >= 400 THEN 1 ELSE 0 END) AS errors,
                   COALESCE(SUM(total_tokens), 0) AS tokens,
                   ROUND(AVG(latency_ms), 0) AS avg_latency_ms
            FROM request_logs
            WHERE created_at >= datetime('now', ?)
            GROUP BY day
            ORDER BY day ASC
            """,
            (f"-{max(1, min(90, days))} days",),
        ).fetchall()
        top_models = conn.execute(
            """
            SELECT model, COUNT(*) AS requests, COALESCE(SUM(total_tokens), 0) AS tokens
            FROM request_logs
            WHERE created_at >= datetime('now', '-30 days')
            GROUP BY model
            ORDER BY requests DESC
            LIMIT 6
            """
        ).fetchall()
        return {
            "daily": [dict(r) for r in daily_rows],
            "top_models": [dict(r) for r in top_models],
        }


def get_db_stats() -> dict:
    with get_db() as conn:
        keys_row = conn.execute(
            """
            SELECT COUNT(*) AS cnt,
                   COALESCE(SUM(total_requests), 0) AS reqs,
                   COALESCE(SUM(total_prompt_tokens + total_completion_tokens), 0) AS tokens
            FROM api_keys WHERE is_active = 1
            """
        ).fetchone()
        all_reqs_row = conn.execute(
            """
            SELECT COALESCE(SUM(total_requests), 0) AS reqs,
                   COALESCE(SUM(total_prompt_tokens + total_completion_tokens), 0) AS tokens
            FROM api_keys
            """
        ).fetchone()
        conv_cnt = conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
        msg_cnt = conn.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0]
        return {
            "active_keys": int(keys_row["cnt"]),
            "total_api_requests": int(all_reqs_row["reqs"]),
            "total_tokens": int(all_reqs_row["tokens"]),
            "total_conversations": int(conv_cnt),
            "total_messages": int(msg_cnt),
        }
