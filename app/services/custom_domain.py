import asyncio
import ipaddress
import os
import socket
from pathlib import Path

import httpx

import config
from db import get_custom_domain_config


def _default_local_port() -> str:
    port_env = os.environ.get("APP_PORT", "").strip()
    return port_env if port_env.isdigit() else "47821"


def get_custom_domain_dir() -> Path:
    env_dir = os.environ.get("DATA_DIR")
    base = Path(env_dir) if env_dir else config.DATA_DIR
    d = base / "custom_domain"
    d.mkdir(parents=True, exist_ok=True)
    return d


def render_caddy_site_block(domain: str, email: str = "", upstream: str = "gateway:47821") -> str:
    tls_line = f"    tls {email}\n" if email else ""
    return (
        f"{domain} {{\n"
        f"{tls_line}"
        f"    encode zstd gzip\n"
        f"    reverse_proxy {upstream} {{\n"
        f"        flush_interval -1\n"
        f"        header_up X-Real-IP {{remote_host}}\n"
        f"    }}\n"
        f"}}\n"
    )


def render_nginx_site_config(domain: str, upstream: str | None = None) -> str:
    target = upstream or f"127.0.0.1:{_default_local_port()}"
    return (
        f"server {{\n"
        f"    listen 80;\n"
        f"    server_name {domain};\n"
        f"    client_max_body_size 16M;\n\n"
        f"    location / {{\n"
        f"        proxy_pass http://{target};\n"
        f"        proxy_http_version 1.1;\n"
        f"        proxy_set_header Host $http_host;\n"
        f"        proxy_set_header X-Real-IP $remote_addr;\n"
        f"        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;\n"
        f"        proxy_set_header X-Forwarded-Host $http_host;\n"
        f"        proxy_set_header X-Forwarded-Proto $scheme;\n"
        f"        proxy_set_header Upgrade $http_upgrade;\n"
        f"        proxy_set_header Connection \"upgrade\";\n"
        f"        proxy_buffering off;\n"
        f"        proxy_cache off;\n"
        f"        proxy_read_timeout 600s;\n"
        f"    }}\n"
        f"}}\n"
    )


def render_apache_vhost_config(domain: str, upstream: str | None = None) -> str:
    target = upstream or f"127.0.0.1:{_default_local_port()}"
    return (
        f"<VirtualHost *:80>\n"
        f"    ServerName {domain}\n"
        f"    ProxyPreserveHost On\n"
        f"    RequestHeader set X-Forwarded-Proto \"expr=%{{REQUEST_SCHEME}}\"\n"
        f"    RewriteEngine On\n"
        f"    RewriteCond %{{HTTP:Upgrade}} websocket [NC]\n"
        f"    RewriteCond %{{HTTP:Connection}} upgrade [NC]\n"
        f"    RewriteRule ^/?(.*) ws://{target}/$1 [P,L]\n"
        f"    ProxyPass / http://{target}/ flushpackets=on\n"
        f"    ProxyPassReverse / http://{target}/\n"
        f"</VirtualHost>\n"
    )


def sync_caddy_site_file(cfg: dict | None = None) -> Path | None:
    current = cfg if cfg is not None else get_custom_domain_config()
    site_file = get_custom_domain_dir() / "site.caddy"
    if current.get("enabled") and current.get("domain") and current.get("mode") == "caddy":
        in_docker = Path("/.dockerenv").exists()
        upstream = "gateway:47821" if (os.name != "nt" and in_docker) else f"127.0.0.1:{_default_local_port()}"
        content = render_caddy_site_block(current["domain"], current.get("email", ""), upstream=upstream)
        site_file.write_text(content, encoding="utf-8")
        return site_file
    if site_file.exists():
        site_file.unlink(missing_ok=True)
    return None


def _resolve_public_ips_sync(domain: str) -> tuple[list[str], list[str]]:
    infos = socket.getaddrinfo(domain, 443, type=socket.SOCK_STREAM)
    public_ips: list[str] = []
    private_ips: list[str] = []
    seen: set[str] = set()
    for info in infos:
        ip_str = info[4][0]
        if ip_str in seen:
            continue
        seen.add(ip_str)
        addr = ipaddress.ip_address(ip_str)
        if addr.is_global:
            public_ips.append(ip_str)
        else:
            private_ips.append(ip_str)
    return public_ips, private_ips


async def check_custom_domain_dns(domain: str) -> dict:
    try:
        public_ips, private_ips = await asyncio.to_thread(_resolve_public_ips_sync, domain)
    except socket.gaierror as exc:
        return {
            "resolved": False,
            "public_ips": [],
            "private_ips": [],
            "https_ok": False,
            "detail": f"DNS lookup failed: {exc}",
        }

    if private_ips and not public_ips:
        return {
            "resolved": True,
            "public_ips": [],
            "private_ips": private_ips,
            "https_ok": False,
            "detail": "Domain resolves to a private/loopback IP. Point DNS A record to your public VPS IP.",
        }

    https_ok = False
    https_detail = "Resolved to public IP."
    if public_ips and not private_ips:
        try:
            async with httpx.AsyncClient(timeout=5.0, follow_redirects=False) as client:
                r = await client.get(f"https://{domain}/health")
                https_ok = r.status_code == 200
                https_detail = (
                    f"HTTPS active on https://{domain} (HTTP {r.status_code})."
                    if https_ok
                    else f"HTTPS responded with HTTP {r.status_code}."
                )
        except Exception:
            https_detail = "DNS resolves to public IP, but HTTPS endpoint is not reachable yet (start proxy or open ports 80/443)."

    return {
        "resolved": bool(public_ips),
        "public_ips": public_ips,
        "private_ips": private_ips,
        "https_ok": https_ok,
        "detail": https_detail,
    }
