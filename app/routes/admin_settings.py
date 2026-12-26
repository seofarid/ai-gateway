import json

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse

import config
from database import (
    create_prompt_preset,
    delete_prompt_preset,
    export_safe_backup,
    get_admin_config,
    get_custom_domain_config,
    list_prompt_presets,
    revoke_all_sessions,
    update_admin_password,
    update_custom_domain_config,
    update_default_system_prompt,
)
from deps import flush_pending_stats, invalidate_local_caches, is_https_request, require_admin_csrf, require_admin_session
from schemas import (
    ChangePasswordRequest,
    CustomDomainCheckRequest,
    CustomDomainRequest,
    DefaultPromptRequest,
    PromptPresetRequest,
)
from security import (
    create_session_token,
    generate_csrf_token,
    validate_custom_domain,
    validate_optional_email,
    verify_password,
)
from services.custom_domain import (
    check_custom_domain_dns,
    render_apache_vhost_config,
    render_caddy_site_block,
    render_nginx_site_config,
    sync_caddy_site_file,
)

router = APIRouter()


def _session_json_response(payload: dict, request: Request, new_ver: int) -> JSONResponse:
    token, sid = create_session_token(new_ver)
    new_csrf = generate_csrf_token(sid)
    resp = JSONResponse({**payload, "csrf_token": new_csrf})
    resp.set_cookie(
        key="session_token",
        value=token,
        httponly=True,
        samesite="lax",
        secure=is_https_request(request),
        max_age=43200,
        path="/",
    )
    return resp


def _tunnel_status_info() -> dict:
    if not config.CLOUDFLARE_TUNNEL_ENABLED_ENV:
        mode = "disabled"
    elif config.TUNNEL_TOKEN_ENV:
        mode = "named"
    else:
        mode = "quick"
    return {
        "enabled": config.CLOUDFLARE_TUNNEL_ENABLED_ENV,
        "mode": mode,
        "has_token": bool(config.TUNNEL_TOKEN_ENV),
    }


def _domain_payload(cfg: dict) -> dict:
    sample_domain = cfg.get("domain") or "ai.yourdomain.com"
    return {
        **cfg,
        "tunnel": _tunnel_status_info(),
        "caddy_config": render_caddy_site_block(sample_domain, cfg.get("email", "")),
        "nginx_config": render_nginx_site_config(sample_domain),
        "apache_config": render_apache_vhost_config(sample_domain),
    }


@router.post("/admin/system-prompt")
async def save_default_system_prompt(payload: DefaultPromptRequest, session: dict = Depends(require_admin_csrf)):
    update_default_system_prompt(payload.system_prompt.strip())
    return {"ok": True}


@router.get("/admin/presets")
async def admin_list_presets(session: dict = Depends(require_admin_session)):
    return {"presets": list_prompt_presets()}


@router.post("/admin/presets")
async def admin_create_preset(payload: PromptPresetRequest, session: dict = Depends(require_admin_csrf)):
    clean_name = " ".join(payload.name.split())[:60]
    clean_prompt = payload.system_prompt.strip()
    if not clean_name or not clean_prompt:
        raise HTTPException(status_code=400, detail="Preset name and instructions are required.")
    pid = create_prompt_preset(clean_name, clean_prompt)
    return {"ok": True, "id": pid, "name": clean_name}


@router.delete("/admin/presets/{preset_id}")
async def admin_delete_preset(preset_id: int, session: dict = Depends(require_admin_csrf)):
    if not delete_prompt_preset(preset_id):
        raise HTTPException(status_code=404, detail="Preset not found.")
    return {"ok": True}


@router.get("/admin/custom-domain")
async def admin_get_custom_domain(session: dict = Depends(require_admin_session)):
    return _domain_payload(get_custom_domain_config())


@router.post("/admin/custom-domain")
async def admin_save_custom_domain(payload: CustomDomainRequest, session: dict = Depends(require_admin_csrf)):
    mode = payload.mode.strip().lower()
    if mode not in {"caddy", "external"}:
        raise HTTPException(status_code=400, detail="Unsupported subdomain proxy mode.")
    trust_mode = payload.proxy_trust_mode.strip().lower()
    if trust_mode not in {"auto", "cloudflare", "reverse_proxy", "none"}:
        raise HTTPException(status_code=400, detail="Unsupported proxy header trust mode.")

    domain = ""
    if payload.enabled or payload.domain.strip():
        try:
            domain = validate_custom_domain(payload.domain)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    try:
        email = validate_optional_email(payload.email)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    update_custom_domain_config(
        enabled=bool(payload.enabled and domain),
        domain=domain,
        mode=mode,
        email=email,
        proxy_trust_mode=trust_mode,
    )
    invalidate_local_caches()
    cfg = get_custom_domain_config()
    sync_caddy_site_file(cfg)
    return _domain_payload(cfg)


@router.post("/admin/custom-domain/check")
async def admin_check_custom_domain(payload: CustomDomainCheckRequest, session: dict = Depends(require_admin_session)):
    try:
        domain = validate_custom_domain(payload.domain)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    result = await check_custom_domain_dns(domain)
    return {"domain": domain, **result}


@router.post("/admin/password")
async def change_password(request: Request, payload: ChangePasswordRequest, session: dict = Depends(require_admin_csrf)):
    admin = get_admin_config()
    if not admin or not verify_password(payload.current_password, admin["password_salt"], admin["password_hash"]):
        raise HTTPException(status_code=400, detail="Current password is incorrect.")
    new_ver = update_admin_password(payload.new_password)
    invalidate_local_caches()
    return _session_json_response({"ok": True, "message": "Password updated successfully."}, request, new_ver)


@router.post("/admin/sessions/revoke")
async def admin_revoke_sessions(request: Request, session: dict = Depends(require_admin_csrf)):
    new_ver = revoke_all_sessions()
    invalidate_local_caches()
    return _session_json_response({"ok": True, "message": "All other browser sessions revoked."}, request, new_ver)


@router.get("/admin/backup/export")
async def admin_export_backup(session: dict = Depends(require_admin_session)):
    flush_pending_stats()
    payload = export_safe_backup()
    return Response(
        content=json.dumps(payload, ensure_ascii=False, indent=2),
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="farid-ai-gateway-backup.json"'},
    )
