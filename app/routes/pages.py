from datetime import datetime
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

import config
from database import get_admin_config, get_session_version
from deps import (
    extract_real_client_ip,
    get_cached_custom_domain,
    is_https_request,
    is_local_proxy_socket,
    login_limiter,
    require_admin_csrf,
    verify_active_admin_token,
)
from security import create_session_token, generate_csrf_token, verify_password

router = APIRouter()
templates = Jinja2Templates(directory=str(config.BASE_DIR / "templates"))


def _render_page(request: Request, template_name: str, active_page: str, extra: dict | None = None):
    token = request.cookies.get("session_token")
    session = verify_active_admin_token(token)
    if not session:
        return RedirectResponse(url="/login", status_code=303)

    admin = get_admin_config()
    custom_domain_cfg = get_cached_custom_domain()
    context = {
        "csrf_token": generate_csrf_token(session["sid"]),
        "active_page": active_page,
        "engine_mode": config.ENGINE_MODE,
        "backend_nodes": len(config.BACKEND_URLS),
        "must_change_password": bool(admin and admin["must_change_password"]),
        "custom_domain_cfg": custom_domain_cfg,
        "app_year": datetime.now(config.BD_TZ).year,
    }
    if extra:
        context.update(extra)
    return templates.TemplateResponse(request=request, name=template_name, context=context)


@router.get("/", response_class=HTMLResponse)
async def root(request: Request):
    token = request.cookies.get("session_token")
    if verify_active_admin_token(token):
        return RedirectResponse(url="/dashboard", status_code=303)
    return RedirectResponse(url="/login", status_code=303)


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    token = request.cookies.get("session_token")
    if verify_active_admin_token(token):
        return RedirectResponse(url="/dashboard", status_code=303)
    return templates.TemplateResponse(
        request=request,
        name="pages/login.html",
        context={"error": None, "app_year": datetime.now(config.BD_TZ).year},
    )


@router.post("/login", response_class=HTMLResponse)
async def login_submit(request: Request, password: str = Form(...)):
    origin = request.headers.get("origin")
    host = request.headers.get("host")
    sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()

    if sec_fetch_site == "cross-site":
        return templates.TemplateResponse(
            request=request,
            name="pages/login.html",
            context={"error": "Cross-origin login request rejected.", "app_year": datetime.now(config.BD_TZ).year},
            status_code=403,
        )

    if origin and host:
        if origin.lower() == "null":
            if sec_fetch_site != "same-origin":
                return templates.TemplateResponse(
                    request=request,
                    name="pages/login.html",
                    context={"error": "Cross-origin login request rejected.", "app_year": datetime.now(config.BD_TZ).year},
                    status_code=403,
                )
        else:
            origin_host = urlparse(origin).netloc.lower()
            custom_cfg = get_cached_custom_domain()
            allowed_hosts = {host.lower()}
            if custom_cfg.get("enabled") and custom_cfg.get("domain"):
                allowed_hosts.add(custom_cfg["domain"].lower())

            sock_ip = request.client.host if request.client else ""
            if is_local_proxy_socket(sock_ip) and custom_cfg.get("proxy_trust_mode", "auto") != "none":
                xfh = request.headers.get("x-forwarded-host", "")
                for candidate in xfh.split(","):
                    clean_h = candidate.strip().lower()
                    if clean_h:
                        allowed_hosts.add(clean_h)

            if origin_host not in allowed_hosts:
                return templates.TemplateResponse(
                    request=request,
                    name="pages/login.html",
                    context={"error": "Cross-origin login request rejected.", "app_year": datetime.now(config.BD_TZ).year},
                    status_code=403,
                )

    client_ip = extract_real_client_ip(request)
    blocked_seconds = login_limiter.is_blocked(client_ip)
    if blocked_seconds > 0:
        return templates.TemplateResponse(
            request=request,
            name="pages/login.html",
            context={
                "error": f"Too many failed attempts. Try again in {blocked_seconds}s.",
                "app_year": datetime.now(config.BD_TZ).year,
            },
            status_code=429,
        )

    admin = get_admin_config()
    if not admin or not verify_password(password, admin["password_salt"], admin["password_hash"]):
        login_limiter.record_failure(client_ip)
        return templates.TemplateResponse(
            request=request,
            name="pages/login.html",
            context={"error": "Invalid password.", "app_year": datetime.now(config.BD_TZ).year},
            status_code=401,
        )

    login_limiter.reset(client_ip)
    session_ver = get_session_version()
    token, _ = create_session_token(session_ver)
    response = RedirectResponse(url="/dashboard", status_code=303)
    response.set_cookie(
        key="session_token",
        value=token,
        httponly=True,
        samesite="lax",
        secure=is_https_request(request),
        max_age=43200,
        path="/",
    )
    return response


@router.post("/logout")
async def logout(session: dict = Depends(require_admin_csrf)):
    response = JSONResponse({"ok": True})
    response.delete_cookie(key="session_token", path="/")
    return response


@router.get("/dashboard", response_class=HTMLResponse)
async def dashboard_page(request: Request):
    return _render_page(request, "pages/dashboard.html", "dashboard")


@router.get("/models", response_class=HTMLResponse)
async def models_page(request: Request):
    return _render_page(request, "pages/models.html", "models")


@router.get("/api-keys", response_class=HTMLResponse)
async def api_keys_page(request: Request):
    return _render_page(request, "pages/api_keys.html", "api_keys")


@router.get("/logs", response_class=HTMLResponse)
async def logs_page(request: Request):
    return _render_page(request, "pages/logs.html", "logs")


@router.get("/docs", response_class=HTMLResponse)
async def docs_page(request: Request):
    return _render_page(request, "pages/docs.html", "docs")


@router.get("/chat", response_class=HTMLResponse)
async def chat_playground_page(request: Request):
    admin = get_admin_config()
    return _render_page(
        request,
        "pages/chat.html",
        "chat",
        {"default_system_prompt": admin["default_system_prompt"] if admin else ""},
    )


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request):
    admin = get_admin_config()
    return _render_page(
        request,
        "pages/settings.html",
        "settings",
        {"default_system_prompt": admin["default_system_prompt"] if admin else ""},
    )
