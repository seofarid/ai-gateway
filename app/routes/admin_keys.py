import csv
import io
import json

from fastapi import APIRouter, Depends, HTTPException, Response

from database import (
    create_api_key_record,
    delete_api_key,
    get_global_api_limits,
    get_usage_analytics,
    list_api_keys,
    list_request_logs,
    rotate_api_key_secret,
    toggle_api_key,
    update_api_key_limits,
    update_global_api_limits,
)
from deps import flush_pending_stats, invalidate_local_caches, pending_key_stats, require_admin_csrf, require_admin_session
from schemas import CreateKeyRequest, GlobalLimitsRequest, UpdateKeyLimitsRequest
from security import generate_api_key, normalize_ip_allowlist, validate_expiry_iso
from services.inference import validate_model_for_engine

router = APIRouter()


@router.get("/admin/api-limits")
async def admin_get_api_limits(session: dict = Depends(require_admin_session)):
    return get_global_api_limits()


@router.post("/admin/api-limits")
async def admin_save_api_limits(payload: GlobalLimitsRequest, session: dict = Depends(require_admin_csrf)):
    update_global_api_limits(payload.key_limit_max, payload.ip_limit_max, payload.window_sec, payload.ip_cooldown_sec)
    invalidate_local_caches()
    return {"ok": True}


@router.get("/admin/keys")
async def admin_get_keys(session: dict = Depends(require_admin_session)):
    flush_pending_stats()
    return {"keys": list_api_keys()}


@router.post("/admin/keys")
async def admin_create_key(payload: CreateKeyRequest, session: dict = Depends(require_admin_csrf)):
    allowed = payload.allowed_model.strip()
    if allowed != "*":
        try:
            allowed = validate_model_for_engine(allowed)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    try:
        ip_allowlist = normalize_ip_allowlist(payload.ip_allowlist)
        expires_at = validate_expiry_iso(payload.expires_at)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    raw_key, prefix, key_hash = generate_api_key()
    key_id = create_api_key_record(
        name=payload.name.strip(),
        key_prefix=prefix,
        key_hash=key_hash,
        allowed_model=allowed,
        rate_limit_max=payload.rate_limit_max,
        rate_limit_window_sec=payload.rate_limit_window_sec,
        ip_limit_max=payload.ip_limit_max,
        ip_cooldown_sec=payload.ip_cooldown_sec,
        bypass_global=payload.bypass_global,
        daily_request_limit=payload.daily_request_limit,
        daily_token_limit=payload.daily_token_limit,
        ip_allowlist=ip_allowlist,
        expires_at=expires_at,
    )
    invalidate_local_caches()
    return {"id": key_id, "api_key": raw_key, "prefix": prefix, "allowed_model": allowed}


@router.post("/admin/keys/{key_id}/limits")
async def admin_update_key_limits(key_id: int, payload: UpdateKeyLimitsRequest, session: dict = Depends(require_admin_csrf)):
    allowed = payload.allowed_model.strip()
    if allowed != "*":
        try:
            allowed = validate_model_for_engine(allowed)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    try:
        ip_allowlist = normalize_ip_allowlist(payload.ip_allowlist)
        expires_at = validate_expiry_iso(payload.expires_at)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if not update_api_key_limits(
        key_id=key_id,
        allowed_model=allowed,
        rate_limit_max=payload.rate_limit_max,
        rate_limit_window_sec=payload.rate_limit_window_sec,
        ip_limit_max=payload.ip_limit_max,
        ip_cooldown_sec=payload.ip_cooldown_sec,
        bypass_global=payload.bypass_global,
        daily_request_limit=payload.daily_request_limit,
        daily_token_limit=payload.daily_token_limit,
        ip_allowlist=ip_allowlist,
        expires_at=expires_at,
    ):
        raise HTTPException(status_code=404, detail="API key not found.")
    invalidate_local_caches()
    return {"ok": True}


@router.post("/admin/keys/{key_id}/rotate")
async def admin_rotate_key(key_id: int, session: dict = Depends(require_admin_csrf)):
    raw_key, prefix, key_hash = generate_api_key()
    if not rotate_api_key_secret(key_id, prefix, key_hash):
        raise HTTPException(status_code=404, detail="API key not found.")
    invalidate_local_caches()
    return {"ok": True, "api_key": raw_key, "prefix": prefix}


@router.post("/admin/keys/{key_id}/toggle")
async def admin_toggle_key(key_id: int, session: dict = Depends(require_admin_csrf)):
    new_state = toggle_api_key(key_id)
    if new_state is None:
        raise HTTPException(status_code=404, detail="API key not found.")
    invalidate_local_caches()
    return {"ok": True, "is_active": new_state}


@router.delete("/admin/keys/{key_id}")
async def admin_delete_key(key_id: int, session: dict = Depends(require_admin_csrf)):
    if not delete_api_key(key_id):
        raise HTTPException(status_code=404, detail="API key not found.")
    invalidate_local_caches()
    pending_key_stats.pop(key_id, None)
    return {"ok": True}


@router.get("/admin/logs")
async def admin_get_logs(
    limit: int = 100,
    offset: int = 0,
    status_filter: str = "",
    model: str = "",
    key_id: int | None = None,
    session: dict = Depends(require_admin_session),
):
    flush_pending_stats()
    return list_request_logs(
        limit=max(1, min(200, limit)),
        offset=max(0, offset),
        status_filter=status_filter,
        model_filter=model,
        key_id=key_id,
    )


@router.get("/admin/logs/export")
async def admin_export_logs(
    format: str = "csv",
    status_filter: str = "",
    model: str = "",
    session: dict = Depends(require_admin_session),
):
    flush_pending_stats()
    logs = list_request_logs(limit=2000, offset=0, status_filter=status_filter, model_filter=model)["logs"]
    if format.lower() == "json":
        return Response(
            content=json.dumps(logs, ensure_ascii=False, indent=2),
            media_type="application/json; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="farid-ai-api-logs.json"'},
        )
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        ["id", "created_at", "key_name", "key_prefix", "client_ip", "endpoint", "model", "status_code", "latency_ms", "prompt_tokens", "completion_tokens", "total_tokens", "is_stream"]
    )
    for row in logs:
        writer.writerow([
            row["id"], row["created_at"], row["key_name"], row["key_prefix"], row["client_ip"],
            row["endpoint"], row["model"], row["status_code"], row["latency_ms"],
            row["prompt_tokens"], row["completion_tokens"], row["total_tokens"], row["is_stream"],
        ])
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="farid-ai-api-logs.csv"'},
    )


@router.get("/admin/analytics")
async def admin_analytics(days: int = 7, session: dict = Depends(require_admin_session)):
    flush_pending_stats()
    return get_usage_analytics(days=days)
