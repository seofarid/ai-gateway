import asyncio
import json
import time
from collections import deque
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse

from database import get_custom_domain_config, get_db_stats
from deps import (
    flush_pending_stats,
    is_local_proxy_socket,
    pending_key_stats,
    require_admin_session,
    verify_active_admin_token,
)
from services.telemetry import (
    backend_inflight,
    get_backend_cluster_snapshot,
    read_cpu_times,
    read_disk_snapshot,
    read_system_metrics,
)

router = APIRouter()


@router.get("/admin/stats")
async def admin_stats(session: dict = Depends(require_admin_session)):
    flush_pending_stats()
    usage = get_db_stats()
    usage["active_inflight"] = sum(backend_inflight.values())
    return {
        "system": read_system_metrics(),
        "usage": usage,
        "backends": get_backend_cluster_snapshot(),
    }


@router.get("/admin/backends")
async def admin_backends(session: dict = Depends(require_admin_session)):
    return {"backends": get_backend_cluster_snapshot()}


@router.websocket("/admin/stats/ws")
async def admin_stats_ws(websocket: WebSocket):
    origin = websocket.headers.get("origin")
    host = websocket.headers.get("host")
    if origin and host:
        origin_host = urlparse(origin).netloc.lower()
        custom_cfg = get_custom_domain_config()
        allowed_hosts = {host.lower()}
        if custom_cfg.get("enabled") and custom_cfg.get("domain"):
            allowed_hosts.add(custom_cfg["domain"].lower())

        sock_ip = websocket.client.host if websocket.client else ""
        if is_local_proxy_socket(sock_ip) and custom_cfg.get("proxy_trust_mode", "auto") != "none":
            xfh = websocket.headers.get("x-forwarded-host", "")
            for candidate in xfh.split(","):
                clean_h = candidate.strip().lower()
                if clean_h:
                    allowed_hosts.add(clean_h)

        if origin_host not in allowed_hosts:
            await websocket.close(code=1008)
            return

    token = websocket.cookies.get("session_token")
    if not verify_active_admin_token(token):
        await websocket.close(code=1008)
        return

    await websocket.accept()
    cpu_samples: deque[tuple[int, int]] = deque(maxlen=5)
    cpu_samples.append(read_cpu_times())
    cached_db = get_db_stats()
    disk_cache = read_disk_snapshot()
    last_db_refresh = time.monotonic()
    last_disk_refresh = time.monotonic()
    try:
        while True:
            now = time.monotonic()
            if now - last_db_refresh >= 1.0:
                cached_db = get_db_stats()
                last_db_refresh = now
            if now - last_disk_refresh >= 0.5:
                disk_cache = read_disk_snapshot()
                last_disk_refresh = now
            cur_total, cur_idle = read_cpu_times()
            cpu_samples.append((cur_total, cur_idle))
            old_total, old_idle = cpu_samples[0]
            dt = cur_total - old_total
            di = cur_idle - old_idle
            cpu_pct = round(max(0.0, min(100.0, ((dt - di) / dt) * 100.0)), 1) if dt > 0 else 0.0
            pending_cnt = sum(vals[0] for vals in pending_key_stats.values())
            pending_tok = sum(vals[1] + vals[2] for vals in pending_key_stats.values())
            usage_payload = {
                **cached_db,
                "total_api_requests": cached_db["total_api_requests"] + pending_cnt,
                "total_tokens": cached_db["total_tokens"] + pending_tok,
                "active_inflight": sum(backend_inflight.values()),
            }
            await websocket.send_json(
                {
                    "system": read_system_metrics(cpu_percent=cpu_pct, disk_cache=disk_cache),
                    "usage": usage_payload,
                }
            )
            await asyncio.sleep(0.05)
    except (WebSocketDisconnect, asyncio.CancelledError, Exception):
        return


@router.get("/admin/stats/stream")
async def admin_stats_stream(request: Request, session: dict = Depends(require_admin_session)):
    async def event_generator():
        cpu_samples: deque[tuple[int, int]] = deque(maxlen=4)
        cpu_samples.append(read_cpu_times())
        cached_db = get_db_stats()
        disk_cache = read_disk_snapshot()
        last_db_refresh = time.monotonic()
        last_disk_refresh = time.monotonic()
        try:
            yield b":" + (b" " * 2048) + b"\n\n"
            while True:
                if await request.is_disconnected():
                    break
                now = time.monotonic()
                if now - last_db_refresh >= 1.0:
                    cached_db = get_db_stats()
                    last_db_refresh = now
                if now - last_disk_refresh >= 0.5:
                    disk_cache = read_disk_snapshot()
                    last_disk_refresh = now
                cur_total, cur_idle = read_cpu_times()
                cpu_samples.append((cur_total, cur_idle))
                old_total, old_idle = cpu_samples[0]
                dt = cur_total - old_total
                di = cur_idle - old_idle
                cpu_pct = round(max(0.0, min(100.0, ((dt - di) / dt) * 100.0)), 1) if dt > 0 else 0.0
                pending_cnt = sum(vals[0] for vals in pending_key_stats.values())
                pending_tok = sum(vals[1] + vals[2] for vals in pending_key_stats.values())
                usage_payload = {
                    **cached_db,
                    "total_api_requests": cached_db["total_api_requests"] + pending_cnt,
                    "total_tokens": cached_db["total_tokens"] + pending_tok,
                    "active_inflight": sum(backend_inflight.values()),
                }
                yield f"data: {json.dumps({'system': read_system_metrics(cpu_percent=cpu_pct, disk_cache=disk_cache), 'usage': usage_payload})}\n\n"
                await asyncio.sleep(0.1)
        except asyncio.CancelledError:
            return

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )
