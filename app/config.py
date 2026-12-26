import os
from datetime import timedelta, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("DATA_DIR", "/app/data"))
UPLOADS_DIR = DATA_DIR / "uploads"
CUSTOM_DOMAIN_DIR = DATA_DIR / "custom_domain"
DB_PATH = DATA_DIR / "panel.db"


def get_data_dir() -> Path:
    env_dir = os.environ.get("DATA_DIR")
    return Path(env_dir) if env_dir else DATA_DIR

ENGINE_MODE = os.environ.get("ENGINE_MODE", "ollama").strip().lower()
OLLAMA_BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://ollama:11434").rstrip("/")
RAW_BACKENDS = os.environ.get(
    "BACKEND_URLS",
    "http://vllm:8000" if ENGINE_MODE == "vllm" else OLLAMA_BASE_URL,
)
BACKEND_URLS = [u.strip().rstrip("/") for u in RAW_BACKENDS.split(",") if u.strip()]
if not BACKEND_URLS:
    BACKEND_URLS = [OLLAMA_BASE_URL]

VLLM_API_KEY = os.environ.get("VLLM_API_KEY", "").strip()
DEFAULT_ADMIN_PASSWORD = os.environ.get("DEFAULT_ADMIN_PASSWORD", "")

CORS_ALLOW_ORIGIN = os.environ.get("CORS_ALLOW_ORIGIN", "*").strip()
PROXY_TRUST_MODE = os.environ.get("PROXY_TRUST_MODE", "auto").strip().lower()

CUSTOM_DOMAIN_ENABLED_ENV = os.environ.get("CUSTOM_DOMAIN_ENABLED", "false").strip().lower() == "true"
CUSTOM_DOMAIN_ENV = os.environ.get("CUSTOM_DOMAIN", "").strip().lower()
CUSTOM_DOMAIN_EMAIL_ENV = os.environ.get("CUSTOM_DOMAIN_EMAIL", "").strip()
CUSTOM_DOMAIN_MODE_ENV = os.environ.get("CUSTOM_DOMAIN_MODE", "caddy").strip().lower()

CLOUDFLARE_TUNNEL_ENABLED_ENV = os.environ.get("CLOUDFLARE_TUNNEL_ENABLED", "true").strip().lower() == "true"
TUNNEL_TOKEN_ENV = os.environ.get("TUNNEL_TOKEN", "").strip()

MAX_ADMIN_BODY_BYTES = 16 * 1024 * 1024
MAX_API_BODY_MB = max(1, min(64, int(os.environ.get("MAX_API_BODY_MB", "12") or "12")))
MAX_PUBLIC_API_BYTES = MAX_API_BODY_MB * 1024 * 1024
MAX_UPLOAD_FILE_BYTES = 8 * 1024 * 1024
MAX_EXTRACTED_CHARS = 24000
MAX_HISTORY_ATTACHMENTS = 2
MAX_HISTORY_IMAGES = 2
MIN_FREE_DISK_GB = 2.0
MAX_HISTORY_MESSAGES = 40
MAX_AUDIT_LOG_ROWS = 10000

BD_TZ = timezone(timedelta(hours=6))

API_KEY_CACHE_TTL_SEC = 5.0
GLOBAL_LIMITS_CACHE_TTL_SEC = 5.0
HF_CACHE_TTL_SEC = 300
STATE_SYNC_INTERVAL_SEC = 1.0
BACKEND_HEALTH_INTERVAL_SEC = 15.0
