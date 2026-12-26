import ipaddress
import os
import time
from pathlib import Path

from fastapi import Depends, Header, HTTPException, Request, status

import config
from database import (
    check_and_increment_daily_request,
    get_active_key_by_hash,
    get_custom_domain_config,
    get_global_api_limits,
    get_session_version,
    get_sync_versions,
)
from security import (
    COOKIE_SECURE,
    CooldownLimiter,
    DynamicWindowLimiter,
    LoginRateLimiter,
    hash_api_key,
    is_ip_in_allowlist,
    is_key_expired,
    verify_csrf_token,
    verify_session_token,
)
from services.usage_tracker import flush_pending_stats, pending_key_stats, record_api_usage


def _live_db_path() -> Path:
    env_dir = os.environ.get("DATA_DIR")
    if env_dir:
        return Path(env_dir) / "panel.db"
    return config.DB_PATH


login_limiter = LoginRateLimiter(_live_db_path, max_failures=5, window_sec=300, lockout_sec=900)
dyn_limiter = DynamicWindowLimiter(_live_db_path)
cooldown_limiter = CooldownLimiter(_live_db_path)

api_key_cache: dict[str, tuple[float, dict]] = {}
global_limits_cache: tuple[float, dict] | None = None
domain_cfg_cache: tuple[float, dict] | None = None
session_ver_cache: tuple[float, int] | None = None
sync_state_cache: tuple[float, dict[str, int]] = (0.0, {})
last_seen_versions: dict[str, int] = {}


def _maybe_sync_versions() -> None:
    global global_limits_cache, domain_cfg_cache, session_ver_cache, sync_state_cache
    now = time.time()
    if sync_state_cache[0] > now:
        return
    versions = get_sync_versions()
    sync_state_cache = (now + config.STATE_SYNC_INTERVAL_SEC, versions)

    if last_seen_versions.get("keys") != versions.get("keys"):
        api_key_cache.clear()
        last_seen_versions["keys"] = versions.get("keys", 1)
    if last_seen_versions.get("limits") != versions.get("limits"):
        global_limits_cache = None
        last_seen_versions["limits"] = versions.get("limits", 1)
    if last_seen_versions.get("domain") != versions.get("domain"):
        domain_cfg_cache = None
        last_seen_versions["domain"] = versions.get("domain", 1)
    if last_seen_versions.get("session") != versions.get("session"):
        session_ver_cache = None
        last_seen_versions["session"] = versions.get("session", 1)


def invalidate_local_caches() -> None:
    global global_limits_cache, domain_cfg_cache, session_ver_cache, sync_state_cache
    api_key_cache.clear()
    global_limits_cache = None
    domain_cfg_cache = None
    session_ver_cache = None
    sync_state_cache = (0.0, {})


def get_cached_global_limits() -> dict:
    global global_limits_cache
    _maybe_sync_versions()
    now = time.time()
    if global_limits_cache and global_limits_cache[0] > now:
        return global_limits_cache[1]
    data = get_global_api_limits()
    global_limits_cache = (now + config.GLOBAL_LIMITS_CACHE_TTL_SEC, data)
    return data


def get_cached_custom_domain() -> dict:
    global domain_cfg_cache
    _maybe_sync_versions()
    now = time.time()
    if domain_cfg_cache and domain_cfg_cache[0] > now:
        return domain_cfg_cache[1]
    data = get_custom_domain_config()
    domain_cfg_cache = (now + 5.0, data)
    return data


def get_cached_session_version() -> int:
    global session_ver_cache
    _maybe_sync_versions()
    now = time.time()
    if session_ver_cache and session_ver_cache[0] > now:
        return session_ver_cache[1]
    ver = get_session_version()
    session_ver_cache = (now + 2.0, ver)
    return ver


def _is_valid_ip(candidate: str) -> str | None:
    clean = candidate.strip()
    if not clean:
        return None
    try:
        return str(ipaddress.ip_address(clean))
    except ValueError:
        return None


def is_local_proxy_socket(sock_ip: str) -> bool:
    try:
        ip_obj = ipaddress.ip_address(sock_ip)
        return ip_obj.is_loopback or ip_obj.is_private
    except ValueError:
        return False


def is_https_request(request: Request) -> bool:
    if COOKIE_SECURE or request.url.scheme == "https":
        return True
    sock_ip = request.client.host if request.client else ""
    if is_local_proxy_socket(sock_ip):
        if request.headers.get("x-forwarded-proto", "").lower() == "https":
            return True
        if '"https"' in request.headers.get("cf-visitor", "").lower():
            return True
    return False


def extract_real_client_ip(request: Request) -> str:
    sock_ip = request.client.host if request.client else "unknown"
    if not is_local_proxy_socket(sock_ip):
        return sock_ip

    domain_cfg = get_cached_custom_domain()
    trust_mode = domain_cfg.get("proxy_trust_mode", "auto")
    if trust_mode == "none":
        return sock_ip

    if trust_mode == "cloudflare":
        cf_ip = _is_valid_ip(request.headers.get("cf-connecting-ip", ""))
        if cf_ip:
            return cf_ip

    if trust_mode == "reverse_proxy":
        real_ip = _is_valid_ip(request.headers.get("x-real-ip", ""))
        if real_ip:
            return real_ip
        xff = request.headers.get("x-forwarded-for", "")
        if xff:
            parts = [p.strip() for p in xff.split(",") if p.strip()]
            if parts:
                valid = _is_valid_ip(parts[-1])
                if valid:
                    return valid
        return sock_ip

    real_ip = _is_valid_ip(request.headers.get("x-real-ip", ""))
    if real_ip:
        return real_ip
    if request.headers.get("cf-ray"):
        cf_ip = _is_valid_ip(request.headers.get("cf-connecting-ip", ""))
        if cf_ip:
            return cf_ip
    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        parts = [p.strip() for p in xff.split(",") if p.strip()]
        if parts:
            valid = _is_valid_ip(parts[-1])
            if valid:
                return valid
    return sock_ip


def _raise_429(detail: str, retry_after: float) -> None:
    wait_s = max(1, int(retry_after + 0.999))
    raise HTTPException(
        status_code=429,
        detail=f"{detail} Retry after {wait_s}s.",
        headers={"Retry-After": str(wait_s)},
    )


def verify_active_admin_token(token: str | None) -> dict | None:
    payload = verify_session_token(token or "")
    if not payload:
        return None
    if int(payload.get("ver", 1)) != get_cached_session_version():
        return None
    return payload


def require_admin_session(request: Request) -> dict:
    token = request.cookies.get("session_token")
    payload = verify_active_admin_token(token)
    if not payload:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    return payload


def require_admin_csrf(
    request: Request,
    session: dict = Depends(require_admin_session),
    x_csrf_token: str | None = Header(default=None),
) -> dict:
    if not verify_csrf_token(session.get("sid", ""), x_csrf_token):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid CSRF token")
    return session


def require_api_key(request: Request, authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer API key")

    raw_key = authorization[len("Bearer "):].strip()
    if not raw_key.startswith(("farid_", "sk-farid-", "sk-vps-")):
        raise HTTPException(status_code=401, detail="Invalid API key format")

    _maybe_sync_versions()
    key_hash = hash_api_key(raw_key)
    now = time.time()
    if len(api_key_cache) > 4096:
        for kh in [k for k, (exp, _) in api_key_cache.items() if exp <= now]:
            del api_key_cache[kh]

    cached = api_key_cache.get(key_hash)
    if cached and cached[0] > now:
        key_dict = dict(cached[1])
    else:
        key_row = get_active_key_by_hash(key_hash)
        if not key_row:
            raise HTTPException(status_code=401, detail="Invalid, paused, or revoked API key")
        key_dict = dict(key_row)
        api_key_cache[key_hash] = (now + config.API_KEY_CACHE_TTL_SEC, dict(key_dict))

    if is_key_expired(key_dict.get("expires_at")):
        raise HTTPException(status_code=401, detail="API key has expired")

    kid = key_dict["id"]
    client_ip = extract_real_client_ip(request)

    allowlist = str(key_dict.get("ip_allowlist") or "").strip()
    if allowlist and not is_ip_in_allowlist(client_ip, allowlist):
        raise HTTPException(status_code=403, detail="Client IP is not in this API key's allowlist")

    bypass = bool(key_dict.get("bypass_global", 0))
    gl = get_cached_global_limits()

    k_win = max(1, int(key_dict.get("rate_limit_window_sec") or 60))
    k_max = int(key_dict.get("rate_limit_max") or 0)
    k_ip_max = int(key_dict.get("ip_limit_max") or 0)
    k_cd = float(key_dict.get("ip_cooldown_sec") or 0.0)

    eff_cd = k_cd if k_cd > 0 else (0.0 if bypass else float(gl["ip_cooldown_sec"]))
    if eff_cd > 0:
        ok, wait_s = cooldown_limiter.check(f"cd:k{kid}:ip:{client_ip}", eff_cd)
        if not ok:
            _raise_429(f"Per-IP cooldown active ({eff_cd:g}s).", wait_s)

    if k_max > 0:
        ok, wait_s = dyn_limiter.check(f"k:{kid}", k_max, k_win)
        if not ok:
            _raise_429(f"API key limit exceeded ({k_max}/{k_win}s).", wait_s)
    elif not bypass and gl["key_limit_max"] > 0:
        ok, wait_s = dyn_limiter.check(f"gk:{kid}", gl["key_limit_max"], gl["window_sec"])
        if not ok:
            _raise_429(f"Global key limit exceeded ({gl['key_limit_max']}/{gl['window_sec']}s).", wait_s)

    if k_ip_max > 0:
        ok, wait_s = dyn_limiter.check(f"kip:{kid}:{client_ip}", k_ip_max, k_win)
        if not ok:
            _raise_429(f"Per-IP key limit exceeded ({k_ip_max}/{k_win}s).", wait_s)
    elif not bypass and gl["ip_limit_max"] > 0:
        ok, wait_s = dyn_limiter.check(f"gip:{client_ip}", gl["ip_limit_max"], gl["window_sec"])
        if not ok:
            _raise_429(f"Global IP limit exceeded ({gl['ip_limit_max']}/{gl['window_sec']}s).", wait_s)

    key_dict["_daily_tracked_atomic"] = False
    key_dict["_client_ip"] = client_ip
    return key_dict


def enforce_inference_quota(key_dict: dict) -> None:
    daily_req_lim = int(key_dict.get("daily_request_limit") or 0)
    daily_tok_lim = int(key_dict.get("daily_token_limit") or 0)
    if daily_req_lim > 0 or daily_tok_lim > 0:
        ok, reason = check_and_increment_daily_request(int(key_dict["id"]), daily_req_lim, daily_tok_lim)
        if not ok:
            _raise_429(reason, 60.0)
        key_dict["_daily_tracked_atomic"] = True


__all__ = [
    "api_key_cache",
    "cooldown_limiter",
    "dyn_limiter",
    "enforce_inference_quota",
    "extract_real_client_ip",
    "flush_pending_stats",
    "get_cached_custom_domain",
    "get_cached_global_limits",
    "get_cached_session_version",
    "invalidate_local_caches",
    "is_https_request",
    "is_local_proxy_socket",
    "login_limiter",
    "pending_key_stats",
    "record_api_usage",
    "require_admin_csrf",
    "require_admin_session",
    "require_api_key",
    "verify_active_admin_token",
]
