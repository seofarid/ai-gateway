from datetime import datetime, timezone

from database import (
    flush_api_key_usage_batch,
    insert_request_log_batch,
    prune_old_request_logs,
)

pending_key_stats: dict[int, list] = {}
pending_request_logs: list[tuple] = []
_prune_counter = 0


def record_api_usage(
    key_row: dict,
    endpoint: str,
    model: str,
    status_code: int,
    latency_ms: int,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    is_stream: bool = False,
) -> None:
    now_iso = datetime.now(timezone.utc).isoformat()
    kid = int(key_row["id"])
    daily_req_inc = 0 if key_row.get("_daily_tracked_atomic") else 1

    prev = pending_key_stats.get(kid)
    if prev is None:
        pending_key_stats[kid] = [1, prompt_tokens, completion_tokens, daily_req_inc, now_iso]
    else:
        prev[0] += 1
        prev[1] += prompt_tokens
        prev[2] += completion_tokens
        prev[3] += daily_req_inc
        prev[4] = now_iso

    total_toks = prompt_tokens + completion_tokens
    pending_request_logs.append(
        (
            kid,
            str(key_row.get("name", ""))[:60],
            str(key_row.get("key_prefix", ""))[:30],
            str(key_row.get("_client_ip", "unknown"))[:64],
            endpoint[:60],
            model[:200],
            int(status_code),
            max(0, int(latency_ms)),
            max(0, int(prompt_tokens)),
            max(0, int(completion_tokens)),
            max(0, int(total_toks)),
            int(is_stream),
            now_iso,
        )
    )


def flush_pending_stats() -> None:
    global _prune_counter
    if pending_key_stats:
        snapshot = list(pending_key_stats.items())
        pending_key_stats.clear()
        flush_api_key_usage_batch(
            [(vals[0], vals[1], vals[2], vals[3], vals[4], kid) for kid, vals in snapshot]
        )
    if pending_request_logs:
        logs_snap = list(pending_request_logs)
        pending_request_logs.clear()
        insert_request_log_batch(logs_snap)
        _prune_counter += len(logs_snap)
        if _prune_counter >= 500:
            _prune_counter = 0
            prune_old_request_logs()
