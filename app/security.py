import base64
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import string
import time
from datetime import datetime, timezone
from pathlib import Path

from rate_limiters import CooldownLimiter, DynamicWindowLimiter, LoginRateLimiter

SESSION_SECRET = os.environ.get("SESSION_SECRET", "")
if len(SESSION_SECRET) < 32:
    raise RuntimeError("SESSION_SECRET must be set and at least 32 characters long.")

COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "false").lower() == "true"
SESSION_TTL_SECONDS = 60 * 60 * 12
PBKDF2_ITERATIONS = 310_000

API_KEY_ALPHABET = string.ascii_letters + string.digits

MODEL_NAME_PATTERN = re.compile(
    r"^(hf\.co/)?[a-zA-Z0-9][a-zA-Z0-9._-]*(/[a-zA-Z0-9][a-zA-Z0-9._-]*)?(:[a-zA-Z0-9._-]+)?$"
)
VLLM_MODEL_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,199}$")
DOMAIN_PATTERN = re.compile(
    r"^(?=.{1,253}$)(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}$"
)
EMAIL_PATTERN = re.compile(r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,63}$")

ALLOWED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
ALLOWED_TEXT_EXTS = {
    ".txt", ".md", ".csv", ".json", ".py", ".php", ".js", ".ts",
    ".jsx", ".tsx", ".html", ".css", ".sql", ".xml", ".yaml", ".yml", ".log", ".sh",
}
ALLOWED_DOC_EXTS = {".pdf", ".docx"}


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    if salt is None:
        salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), PBKDF2_ITERATIONS)
    return salt, dk.hex()


def verify_password(password: str, salt: str, expected_hash: str) -> bool:
    _, candidate = hash_password(password, salt)
    return hmac.compare_digest(candidate, expected_hash)


def create_session_token(session_version: int = 1) -> tuple[str, str]:
    sid = secrets.token_hex(16)
    payload = {
        "sub": "admin",
        "sid": sid,
        "ver": int(session_version),
        "exp": int(time.time()) + SESSION_TTL_SECONDS,
    }
    encoded_payload = _b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signature = hmac.new(SESSION_SECRET.encode("utf-8"), encoded_payload.encode("ascii"), hashlib.sha256).digest()
    return f"{encoded_payload}.{_b64encode(signature)}", sid


def verify_session_token(token: str) -> dict | None:
    if not token or "." not in token:
        return None
    try:
        encoded_payload, encoded_sig = token.split(".", 1)
        expected_sig = hmac.new(SESSION_SECRET.encode("utf-8"), encoded_payload.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(expected_sig, _b64decode(encoded_sig)):
            return None
        payload = json.loads(_b64decode(encoded_payload).decode("utf-8"))
        if payload.get("sub") != "admin" or int(payload.get("exp", 0)) <= int(time.time()):
            return None
        return payload
    except Exception:
        return None


def generate_csrf_token(sid: str) -> str:
    return hmac.new(SESSION_SECRET.encode("utf-8"), f"csrf:{sid}".encode("utf-8"), hashlib.sha256).hexdigest()


def verify_csrf_token(sid: str, provided_token: str | None) -> bool:
    if not sid or not provided_token:
        return False
    return hmac.compare_digest(generate_csrf_token(sid), provided_token)


def generate_api_key() -> tuple[str, str, str]:
    token_part = "".join(secrets.choice(API_KEY_ALPHABET) for _ in range(40))
    raw_key = f"farid_{token_part}"
    prefix = f"{raw_key[:14]}..."
    return raw_key, prefix, hash_api_key(raw_key)


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def sanitize_filename(raw_name: str | None) -> str:
    base = Path(raw_name or "file").name
    cleaned = re.sub(r"[^a-zA-Z0-9._-]", "_", base)[:80]
    return cleaned or "uploaded_file"


def validate_image_magic(data: bytes, ext: str) -> str | None:
    if ext == ".png" and data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if ext in {".jpg", ".jpeg"} and data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if ext == ".webp" and len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def validate_vllm_model_id(raw_input: str) -> str:
    value = raw_input.strip()
    if ".." in value or not VLLM_MODEL_PATTERN.match(value):
        raise ValueError("Invalid vLLM model identifier.")
    return value


def normalize_and_validate_model(raw_input: str) -> str:
    value = raw_input.strip()
    if value.startswith("https://huggingface.co/"):
        value = "hf.co/" + value[len("https://huggingface.co/"):].strip("/")
    elif value.startswith("http://"):
        raise ValueError("Insecure HTTP URLs are rejected. Use owner/repo or HTTPS Hugging Face URL.")
    elif "/" in value and not value.startswith("hf.co/"):
        value = "hf.co/" + value

    if ".." in value or len(value) > 200 or not MODEL_NAME_PATTERN.match(value):
        raise ValueError("Invalid model format. Example: gemma4:e2b-it-qat or qwen3:8b")

    expected_slashes = 2 if value.startswith("hf.co/") else 0
    if value.count("/") > expected_slashes:
        raise ValueError("Provide only 'owner/repo' (without /tree/main or filenames).")

    return value


def is_model_allowed(allowed_model: str, requested_model: str) -> bool:
    if allowed_model == "*":
        return True
    return allowed_model.removesuffix(":latest") == requested_model.removesuffix(":latest")


def validate_custom_domain(raw_domain: str) -> str:
    candidate = raw_domain.strip().lower()
    if candidate.startswith(("http://", "https://")):
        candidate = candidate.split("://", 1)[1]
    candidate = candidate.split("/", 1)[0].split(":", 1)[0].rstrip(".")
    if not candidate or candidate in {"localhost", "localhost.localdomain"} or not DOMAIN_PATTERN.match(candidate):
        raise ValueError("Enter a valid subdomain hostname, e.g. ai.yourdomain.com")
    return candidate


def validate_optional_email(raw_email: str) -> str:
    clean = raw_email.strip()
    if not clean:
        return ""
    if not EMAIL_PATTERN.match(clean):
        raise ValueError("Enter a valid email address for TLS certificate notices.")
    return clean


def normalize_ip_allowlist(raw_list: str) -> str:
    entries = [p.strip() for p in raw_list.split(",") if p.strip()]
    normalized: list[str] = []
    for entry in entries:
        try:
            net = ipaddress.ip_network(entry, strict=False)
            normalized.append(str(net) if "/" in entry else str(ipaddress.ip_address(entry)))
        except ValueError:
            raise ValueError(f"Invalid IP or CIDR in allowlist: {entry}")
    return ", ".join(normalized)


def is_ip_in_allowlist(client_ip: str, allowlist: str) -> bool:
    clean = (allowlist or "").strip()
    if not clean:
        return True
    try:
        addr = ipaddress.ip_address(client_ip)
    except ValueError:
        return False
    for entry in clean.split(","):
        token = entry.strip()
        if not token:
            continue
        try:
            if "/" in token:
                if addr in ipaddress.ip_network(token, strict=False):
                    return True
            elif addr == ipaddress.ip_address(token):
                return True
        except ValueError:
            continue
    return False


def validate_expiry_iso(raw_exp: str | None) -> str | None:
    if not raw_exp or not raw_exp.strip():
        return None
    val = raw_exp.strip()
    if len(val) == 10 and re.match(r"^\d{4}-\d{2}-\d{2}$", val):
        val = f"{val}T23:59:59+00:00"
    try:
        dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    except ValueError:
        raise ValueError("Invalid expiration date format (use YYYY-MM-DD or ISO timestamp).")


def is_key_expired(expires_at: str | None) -> bool:
    if not expires_at:
        return False
    try:
        dt = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt <= datetime.now(timezone.utc)
    except ValueError:
        return False


__all__ = [
    "ALLOWED_DOC_EXTS",
    "ALLOWED_IMAGE_EXTS",
    "ALLOWED_TEXT_EXTS",
    "COOKIE_SECURE",
    "CooldownLimiter",
    "DynamicWindowLimiter",
    "LoginRateLimiter",
    "create_session_token",
    "generate_api_key",
    "generate_csrf_token",
    "hash_api_key",
    "hash_password",
    "is_ip_in_allowlist",
    "is_key_expired",
    "is_model_allowed",
    "normalize_and_validate_model",
    "normalize_ip_allowlist",
    "sanitize_filename",
    "validate_custom_domain",
    "validate_expiry_iso",
    "validate_image_magic",
    "validate_optional_email",
    "validate_vllm_model_id",
    "verify_csrf_token",
    "verify_password",
    "verify_session_token",
]
