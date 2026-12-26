import asyncio
import os
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

import config
from database import init_db
from deps import flush_pending_stats, is_https_request
from routes.admin_api import router as admin_router
from routes.chat_api import router as chat_router
from routes.openai_api import router as openai_router
from routes.pages import router as pages_router
from services.custom_domain import sync_caddy_site_file
from services.telemetry import probe_backends


async def _stats_flush_loop():
    while True:
        await asyncio.sleep(5)
        try:
            flush_pending_stats()
        except Exception:
            pass


async def _backend_probe_loop(app_instance: FastAPI):
    while True:
        try:
            await probe_backends(app_instance.state.http_client)
        except Exception:
            pass
        await asyncio.sleep(config.BACKEND_HEALTH_INTERVAL_SEC)


@asynccontextmanager
async def lifespan(app_instance: FastAPI):
    config.get_data_dir().mkdir(parents=True, exist_ok=True)
    init_db(os.environ.get("DEFAULT_ADMIN_PASSWORD", config.DEFAULT_ADMIN_PASSWORD))
    sync_caddy_site_file()

    limits = httpx.Limits(max_connections=2000, max_keepalive_connections=400, keepalive_expiry=30.0)
    app_instance.state.http_client = httpx.AsyncClient(
        limits=limits,
        timeout=httpx.Timeout(connect=10.0, read=600.0, write=60.0, pool=30.0),
    )
    app_instance.state.pull_task = None
    flush_task = asyncio.create_task(_stats_flush_loop())
    probe_task = asyncio.create_task(_backend_probe_loop(app_instance))
    try:
        yield
    finally:
        flush_task.cancel()
        probe_task.cancel()
        if getattr(app_instance.state, "pull_task", None) is not None and not app_instance.state.pull_task.done():
            app_instance.state.pull_task.cancel()
        try:
            flush_pending_stats()
        except Exception:
            pass
        await app_instance.state.http_client.aclose()


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(config.BASE_DIR / "static")), name="static")


def _allowed_cors_origin(request_origin: str | None) -> str | None:
    if not request_origin:
        return None
    raw = config.CORS_ALLOW_ORIGIN
    if not raw:
        return None
    if raw == "*":
        return "*"
    origins = {o.strip().rstrip("/") for o in raw.split(",") if o.strip()}
    if request_origin.rstrip("/") in origins:
        return request_origin
    return None


@app.middleware("http")
async def security_and_cors_middleware(request: Request, call_next):
    path = request.url.path
    is_public_api = path.startswith("/v1/") or path in {"/health", "/healthz"}

    if is_public_api and request.method == "OPTIONS":
        cors_origin = _allowed_cors_origin(request.headers.get("origin"))
        headers = {
            "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
            "Access-Control-Allow-Headers": "Authorization, Content-Type",
            "Access-Control-Max-Age": "600",
        }
        if cors_origin:
            headers["Access-Control-Allow-Origin"] = cors_origin
            if cors_origin != "*":
                headers["Vary"] = "Origin"
        return JSONResponse({}, status_code=204, headers=headers)

    content_length = request.headers.get("content-length")
    if content_length:
        try:
            limit = config.MAX_ADMIN_BODY_BYTES if path.startswith("/admin/") else config.MAX_PUBLIC_API_BYTES
            if int(content_length) > limit:
                return JSONResponse({"detail": "Payload too large"}, status_code=413)
        except ValueError:
            return JSONResponse({"detail": "Invalid Content-Length"}, status_code=400)

    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Permissions-Policy"] = "geolocation=(), microphone=(self), camera=()"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self'; "
        "img-src 'self' data:; "
        "media-src 'self' blob:; "
        "connect-src 'self' ws: wss:; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self';"
    )
    if is_https_request(request):
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    if path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    if is_public_api:
        cors_origin = _allowed_cors_origin(request.headers.get("origin"))
        if cors_origin:
            response.headers["Access-Control-Allow-Origin"] = cors_origin
            if cors_origin != "*":
                response.headers["Vary"] = "Origin"
    return response


app.include_router(pages_router)
app.include_router(admin_router)
app.include_router(chat_router)
app.include_router(openai_router)
