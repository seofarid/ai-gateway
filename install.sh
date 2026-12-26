#!/usr/bin/env bash
set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/seofarid/ai-gateway.git}"
INSTALL_DIR="/opt/ai-gateway"
DEFAULT_MODEL="${DEFAULT_MODEL:-gemma4:e2b-it-qat}"

USER_ENGINE_MODE="${ENGINE_MODE:-}"
VLLM_IMAGE="${VLLM_IMAGE:-}"
VLLM_MODEL="${VLLM_MODEL:-Qwen/Qwen3-8B}"
HF_TOKEN="${HF_TOKEN:-}"
CUSTOM_DOMAIN_ENABLED="${CUSTOM_DOMAIN_ENABLED:-false}"
CUSTOM_DOMAIN="${CUSTOM_DOMAIN:-}"
CUSTOM_DOMAIN_EMAIL="${CUSTOM_DOMAIN_EMAIL:-}"
CUSTOM_DOMAIN_MODE="${CUSTOM_DOMAIN_MODE:-caddy}"
CLOUDFLARE_TUNNEL_ENABLED="${CLOUDFLARE_TUNNEL_ENABLED:-true}"
TUNNEL_TOKEN="${TUNNEL_TOKEN:-}"

if [ "$EUID" -ne 0 ]; then
  echo "Please run as root (e.g. sudo bash install.sh)"
  exit 1
fi

echo "[1/7] Installing required base packages..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq curl git openssl ufw iproute2 python3 ca-certificates >/dev/null

echo "[2/7] Checking Docker installation..."
if ! command -v docker >/dev/null 2>&1; then
  curl -fsSL https://get.docker.com | sh
  systemctl enable --now docker
fi

if [ -n "$USER_ENGINE_MODE" ]; then
  ENGINE_MODE="$USER_ENGINE_MODE"
elif command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi >/dev/null 2>&1 && docker info 2>/dev/null | grep -qi nvidia; then
  ENGINE_MODE="vllm"
  echo "NVIDIA GPU detected with Docker runtime -> selecting high-concurrency vLLM mode."
else
  ENGINE_MODE="ollama"
  echo "No NVIDIA GPU detected -> selecting Ollama CPU mode."
fi

if [ -z "$VLLM_IMAGE" ]; then
  if echo "$VLLM_MODEL" | grep -qi "gemma-4"; then
    VLLM_IMAGE="vllm/vllm-openai:gemma4"
  else
    VLLM_IMAGE="vllm/vllm-openai:latest"
  fi
fi

echo "[3/7] Optimizing storage location & swap..."
ROOT_AVAIL_KB="$(df -Pk / | awk 'NR==2 {print $4}')"
DATA_AVAIL_KB=0
if [ -d /data ] && mountpoint -q /data 2>/dev/null; then
  DATA_AVAIL_KB="$(df -Pk /data | awk 'NR==2 {print $4}')"
fi

CURRENT_DOCKER_ROOT="$(docker info --format '{{.DockerRootDir}}' 2>/dev/null || echo '')"
if [ "$DATA_AVAIL_KB" -gt "$ROOT_AVAIL_KB" ] && [ "$DATA_AVAIL_KB" -gt 8000000 ] && [ "$CURRENT_DOCKER_ROOT" != "/data/docker" ]; then
  echo "Detected larger /data disk; configuring Docker storage at /data/docker..."
  SHOULD_SWITCH=1
  if [ -d /var/lib/docker ] && [ "$(ls -A /var/lib/docker 2>/dev/null | wc -l)" -gt 0 ]; then
    DOCKER_KB="$(du -sk /var/lib/docker | awk '{print $1}')"
    if [ "$DATA_AVAIL_KB" -le $((DOCKER_KB + 1048576)) ]; then
      SHOULD_SWITCH=0
    fi
  fi

  if [ "$SHOULD_SWITCH" -eq 1 ]; then
    docker ps -q | xargs -r docker stop >/dev/null 2>&1 || true
    systemctl stop docker docker.socket containerd >/dev/null 2>&1 || true
    mkdir -p /data/docker
    if [ -d /var/lib/docker ] && [ "$(ls -A /var/lib/docker 2>/dev/null | wc -l)" -gt 0 ]; then
      cp -a /var/lib/docker/. /data/docker/
    fi
    python3 -c 'import json, pathlib; p = pathlib.Path("/etc/docker/daemon.json"); p.parent.mkdir(parents=True, exist_ok=True); d = json.loads(p.read_text()) if p.exists() and p.read_text().strip() else {}; d["data-root"] = "/data/docker"; p.write_text(json.dumps(d, indent=2) + "\n")'
    systemctl start containerd docker
    NEW_ROOT="$(docker info --format '{{.DockerRootDir}}' 2>/dev/null || echo '')"
    if [ "$NEW_ROOT" = "/data/docker" ] && [ -d /var/lib/docker ]; then
      rm -rf /var/lib/docker
    fi
  fi
fi

if [ "$(swapon --show --noheadings 2>/dev/null | wc -l)" -eq 0 ]; then
  SWAP_PATH="/swapfile"
  if [ "$DATA_AVAIL_KB" -gt 6000000 ]; then
    SWAP_PATH="/data/swapfile"
  fi
  if [ ! -f "$SWAP_PATH" ]; then
    if fallocate -l 4G "$SWAP_PATH" 2>/dev/null || dd if=/dev/zero of="$SWAP_PATH" bs=1M count=4096 status=none 2>/dev/null; then
      chmod 600 "$SWAP_PATH"
      if mkswap "$SWAP_PATH" >/dev/null 2>&1 && swapon "$SWAP_PATH" 2>/dev/null; then
        echo "${SWAP_PATH} none swap sw 0 0" >> /etc/fstab
      else
        rm -f "$SWAP_PATH"
      fi
    fi
  fi
fi

echo "[4/7] Cloning/Updating repository..."
if [ -d "$INSTALL_DIR/.git" ]; then
  git -C "$INSTALL_DIR" remote set-url origin "$REPO_URL"
  git -C "$INSTALL_DIR" pull --ff-only
else
  git clone "$REPO_URL" "$INSTALL_DIR"
fi

cd "$INSTALL_DIR"

for cname in ai_ollama ai_vllm ai_gateway ai_tunnel ai_caddy; do
  if docker inspect "$cname" >/dev/null 2>&1; then
    OWNER_DIR="$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' "$cname" 2>/dev/null || echo '')"
    if [ "$OWNER_DIR" != "$INSTALL_DIR" ]; then
      docker rm -f "$cname" >/dev/null 2>&1 || true
    fi
  fi
done

APP_PORT="${APP_PORT:-80}"
if [ "$CUSTOM_DOMAIN_ENABLED" = "true" ] && [ "$CUSTOM_DOMAIN_MODE" = "caddy" ] && [ "$APP_PORT" = "80" ]; then
  APP_PORT="8080"
fi
if ss -tuln 2>/dev/null | grep -qE ":${APP_PORT}[[:space:]]"; then
  APP_PORT="8080"
fi

echo "[5/7] Generating secure .env configuration..."
NEW_PASS=""
if [ ! -f .env ]; then
  SESSION_SECRET="$(openssl rand -hex 32)"
  NEW_PASS="$(openssl rand -hex 10)"
  if [ "$ENGINE_MODE" = "vllm" ]; then
    BACKENDS="http://vllm:8000"
    KEY_RL="6000"
    IP_RL="0"
  else
    BACKENDS="http://ollama:11434"
    KEY_RL="60"
    IP_RL="120"
  fi
  cat > .env <<EOF
APP_PORT=${APP_PORT}
SESSION_SECRET=${SESSION_SECRET}
DEFAULT_ADMIN_PASSWORD=${NEW_PASS}
COOKIE_SECURE=false
GATEWAY_WORKERS=4
MAX_API_BODY_MB=12
PROXY_TRUST_MODE=auto
ENGINE_MODE=${ENGINE_MODE}
OLLAMA_BASE_URL=http://ollama:11434
OLLAMA_NUM_PARALLEL=1
BACKEND_URLS=${BACKENDS}
VLLM_API_KEY=
API_KEY_RATE_LIMIT=${KEY_RL}
API_IP_RATE_LIMIT=${IP_RL}
VLLM_IMAGE=${VLLM_IMAGE}
VLLM_MODEL=${VLLM_MODEL}
HF_TOKEN=${HF_TOKEN}
VLLM_GPU_MEM=0.90
VLLM_MAX_MODEL_LEN=16384
VLLM_MAX_NUM_SEQS=256
VLLM_KV_DTYPE=auto
VLLM_TP_SIZE=1
CORS_ALLOW_ORIGIN=*
CLOUDFLARE_TUNNEL_ENABLED=${CLOUDFLARE_TUNNEL_ENABLED}
TUNNEL_TOKEN=${TUNNEL_TOKEN}
CUSTOM_DOMAIN_ENABLED=${CUSTOM_DOMAIN_ENABLED}
CUSTOM_DOMAIN=${CUSTOM_DOMAIN}
CUSTOM_DOMAIN_EMAIL=${CUSTOM_DOMAIN_EMAIL}
CUSTOM_DOMAIN_MODE=${CUSTOM_DOMAIN_MODE}
EOF
  chmod 600 .env
else
  APP_PORT="$(grep -E '^APP_PORT=' .env | cut -d'=' -f2- || echo '80')"
  APP_PORT="${APP_PORT:-80}"
  if [ -z "$USER_ENGINE_MODE" ]; then
    ENGINE_MODE="$(grep -E '^ENGINE_MODE=' .env | cut -d'=' -f2- || echo 'ollama')"
    ENGINE_MODE="${ENGINE_MODE:-ollama}"
  fi
  CUSTOM_DOMAIN_ENABLED="$(grep -E '^CUSTOM_DOMAIN_ENABLED=' .env | cut -d'=' -f2- || echo 'false')"
  CUSTOM_DOMAIN="$(grep -E '^CUSTOM_DOMAIN=' .env | cut -d'=' -f2- || echo '')"
  CUSTOM_DOMAIN_MODE="$(grep -E '^CUSTOM_DOMAIN_MODE=' .env | cut -d'=' -f2- || echo 'caddy')"
  CLOUDFLARE_TUNNEL_ENABLED="$(grep -E '^CLOUDFLARE_TUNNEL_ENABLED=' .env | cut -d'=' -f2- || echo 'true')"
  TUNNEL_TOKEN="$(grep -E '^TUNNEL_TOKEN=' .env | cut -d'=' -f2- || echo '')"
fi

echo "[6/7] Configuring firewall..."
set +e
ufw allow OpenSSH >/dev/null 2>&1 || ufw allow 22/tcp >/dev/null 2>&1
ufw allow "${APP_PORT}/tcp" >/dev/null 2>&1
if [ "$CUSTOM_DOMAIN_ENABLED" = "true" ] && [ "$CUSTOM_DOMAIN_MODE" = "caddy" ]; then
  ufw allow 80/tcp >/dev/null 2>&1
  ufw allow 443/tcp >/dev/null 2>&1
fi
ufw --force enable >/dev/null 2>&1
UFW_STATUS=$?
if [ $UFW_STATUS -ne 0 ] && [ -f /etc/default/ufw ]; then
  sed -i 's/^IPV6=yes/IPV6=no/' /etc/default/ufw
  ufw --force enable >/dev/null 2>&1
  UFW_STATUS=$?
fi
set -e

echo "[7/7] Starting AI Gateway (${ENGINE_MODE} mode)..."
docker builder prune -f >/dev/null 2>&1 || true

COMPOSE_ARGS=()
if [ "$ENGINE_MODE" = "vllm" ]; then
  COMPOSE_ARGS+=(-f docker-compose.vllm.yml)
else
  COMPOSE_ARGS+=(-f docker-compose.yml)
fi

if [ "$CUSTOM_DOMAIN_ENABLED" = "true" ] && [ "$CUSTOM_DOMAIN_MODE" = "caddy" ] && [ -n "$CUSTOM_DOMAIN" ]; then
  COMPOSE_ARGS+=(-f docker-compose.custom-domain.yml)
fi

if [ "$CLOUDFLARE_TUNNEL_ENABLED" = "false" ]; then
  COMPOSE_ARGS+=(-f docker-compose.no-tunnel.yml)
elif [ -n "$TUNNEL_TOKEN" ]; then
  COMPOSE_ARGS+=(-f docker-compose.named-tunnel.yml)
fi

docker compose "${COMPOSE_ARGS[@]}" up -d --build --remove-orphans

for _ in $(seq 1 15); do
  if curl -fsS "http://127.0.0.1:${APP_PORT}/health" >/dev/null 2>&1; then
    break
  fi
  sleep 2
done

if [ -n "${NEW_PASS}" ]; then
  docker exec ai_gateway python3 -c '
import os
from database import get_db, get_admin_config
from security import hash_password
cfg = get_admin_config()
if cfg and cfg["must_change_password"] == 1:
    salt, pw_hash = hash_password(os.environ["DEFAULT_ADMIN_PASSWORD"])
    with get_db() as conn:
        conn.execute(
            "UPDATE admin_config SET password_salt = ?, password_hash = ? WHERE id = 1",
            (salt, pw_hash),
        )
' >/dev/null 2>&1 || true
fi

if [ "$ENGINE_MODE" != "vllm" ]; then
  for _ in $(seq 1 15); do
    if docker exec ai_ollama ollama list >/dev/null 2>&1; then
      break
    fi
    sleep 2
  done

  INSTALLED_LIST="$(docker exec ai_ollama ollama list 2>/dev/null || true)"
  DOCKER_ROOT="$(docker info --format '{{.DockerRootDir}}' 2>/dev/null || echo '/var/lib/docker')"
  if echo "$INSTALLED_LIST" | grep -qiF "$DEFAULT_MODEL"; then
    echo "Default model already installed: ${DEFAULT_MODEL}"
  else
    DOCKER_AVAIL_KB="$(df -Pk "$DOCKER_ROOT" 2>/dev/null | awk 'NR==2 {print $4}' || echo '0')"
    if [ "$DOCKER_AVAIL_KB" -gt 4800000 ]; then
      echo "Installing default model (${DEFAULT_MODEL})..."
      docker exec ai_ollama ollama pull "$DEFAULT_MODEL" || echo "Skipped ${DEFAULT_MODEL}; you can install from dashboard."
    else
      echo "Low disk space for ${DEFAULT_MODEL} (<4.8 GB free); skipping."
    fi
  fi
fi

TUNNEL_URL=""
if [ "$CLOUDFLARE_TUNNEL_ENABLED" != "false" ] && [ -z "$TUNNEL_TOKEN" ]; then
  for _ in $(seq 1 15); do
    TUNNEL_URL="$(docker logs ai_tunnel 2>&1 | grep -oE 'https://[a-zA-Z0-9.-]+\.trycloudflare\.com' | tail -n 1 || true)"
    if [ -n "$TUNNEL_URL" ]; then
      break
    fi
    sleep 2
  done
fi

DISPLAY_PASS=""
PASS_NOTE=""
MUST_CHANGE="$(docker exec ai_gateway python3 -c "import sqlite3; c=sqlite3.connect('file:/app/data/panel.db?mode=ro', uri=True); r=c.execute('SELECT must_change_password FROM admin_config WHERE id=1').fetchone(); print(r[0] if r else 1)" 2>/dev/null || echo '1')"
if [ "$MUST_CHANGE" = "1" ]; then
  if [ -n "${NEW_PASS}" ]; then
    DISPLAY_PASS="${NEW_PASS}"
  else
    DISPLAY_PASS="$(grep -E '^DEFAULT_ADMIN_PASSWORD=' .env | cut -d'=' -f2- || echo '')"
  fi
else
  PASS_NOTE="Custom password active (already changed in dashboard)."
fi

PUBLIC_IP="$(curl -4 -s --max-time 5 https://ifconfig.me || curl -4 -s --max-time 5 https://api.ipify.org || echo 'YOUR_VPS_IP')"

echo ""
echo "=========================================================="
echo " Setup Complete! Engine Mode: ${ENGINE_MODE}"
if [ "$CUSTOM_DOMAIN_ENABLED" = "true" ] && [ -n "$CUSTOM_DOMAIN" ]; then
  echo " Custom Subdomain         : https://${CUSTOM_DOMAIN}"
fi
if [ -n "$TUNNEL_URL" ]; then
  echo " HTTPS Link (Fast Tunnel) : ${TUNNEL_URL}"
elif [ "$CLOUDFLARE_TUNNEL_ENABLED" != "false" ] && [ -n "$TUNNEL_TOKEN" ]; then
  echo " Cloudflare Named Tunnel  : Active (via TUNNEL_TOKEN)"
fi
if [ "${APP_PORT}" = "80" ]; then
  echo " Direct IP Link           : http://${PUBLIC_IP}"
else
  echo " Direct IP Link           : http://${PUBLIC_IP}:${APP_PORT}"
fi
if [ -n "${DISPLAY_PASS}" ]; then
  echo " Default Password         : ${DISPLAY_PASS}"
  echo " (Save this password and change it right after login!)"
elif [ -n "${PASS_NOTE}" ]; then
  echo " Password Info            : ${PASS_NOTE}"
fi
echo "=========================================================="
