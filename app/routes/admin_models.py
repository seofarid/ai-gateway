import asyncio
import json
import re
import shutil
import time

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request

import config
from deps import require_admin_csrf, require_admin_session
from schemas import ModelActionRequest
from security import normalize_and_validate_model
from services.telemetry import backend_headers, select_backend

router = APIRouter()

HF_CACHE: dict[tuple[str, str], tuple[float, list[dict]]] = {}
HF_QUERY_PATTERN = re.compile(r"^[a-zA-Z0-9 ._-]{1,50}$")
ALLOWED_HF_SORTS = {"trendingScore", "lastModified", "downloads"}

pull_lock = asyncio.Lock()
pull_state: dict = {"in_progress": False, "model": None, "status": "idle", "percent": 0, "error": None}


@router.get("/admin/hf/search")
async def admin_hf_search(request: Request, q: str = "gemma-4", sort: str = "trendingScore", session: dict = Depends(require_admin_session)):
    query = q.strip() or "gemma-4"
    if not HF_QUERY_PATTERN.match(query):
        raise HTTPException(status_code=400, detail="Invalid search query")
    if sort not in ALLOWED_HF_SORTS:
        sort = "trendingScore"
    cache_key = (query.lower(), sort)
    now = time.time()
    cached = HF_CACHE.get(cache_key)
    if cached and (now - cached[0]) < config.HF_CACHE_TTL_SEC:
        return {"models": cached[1], "cached": True}
    try:
        resp = await request.app.state.http_client.get(
            "https://huggingface.co/api/models",
            params={"search": query, "filter": "gguf", "sort": sort, "direction": "-1", "limit": "20"},
            timeout=10.0,
        )
        resp.raise_for_status()
        raw_models = resp.json()
    except Exception:
        return {"models": [], "error": "Could not reach Hugging Face registry."}
    results = []
    for item in raw_models if isinstance(raw_models, list) else []:
        if item.get("gated") or item.get("private"):
            continue
        repo_id = item.get("id", "")
        if not repo_id or "/" not in repo_id:
            continue
        try:
            normalize_and_validate_model(repo_id)
        except ValueError:
            continue
        results.append(
            {
                "id": repo_id,
                "downloads": int(item.get("downloads") or 0),
                "likes": int(item.get("likes") or 0),
                "last_modified": (item.get("lastModified") or "")[:10],
            }
        )
        if len(results) >= 8:
            break
    HF_CACHE[cache_key] = (now, results)
    return {"models": results, "cached": False}


async def _background_pull_model(http_client: httpx.AsyncClient, model_name: str):
    global pull_state
    try:
        async with http_client.stream(
            "POST",
            f"{config.OLLAMA_BASE_URL}/api/pull",
            json={"model": model_name, "stream": True},
            timeout=httpx.Timeout(connect=10.0, read=1800.0, write=30.0, pool=10.0),
        ) as resp:
            if resp.status_code != 200:
                body = (await resp.aread()).decode("utf-8", errors="replace")
                pull_state.update({"in_progress": False, "status": "error", "error": f"Ollama error: {body[:200]}"})
                return
            async for line in resp.aiter_lines():
                if not line.strip():
                    continue
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if "error" in data:
                    pull_state.update({"in_progress": False, "status": "error", "error": str(data["error"])[:200]})
                    return
                total = data.get("total", 0)
                completed = data.get("completed", 0)
                percent = int((completed / total) * 100) if total > 0 else pull_state.get("percent", 0)
                pull_state.update({"in_progress": True, "status": data.get("status", "downloading"), "percent": min(percent, 100), "error": None})
        pull_state.update({"in_progress": False, "status": "completed", "percent": 100, "error": None})
    except asyncio.CancelledError:
        pull_state.update({"in_progress": False, "status": "cancelled", "error": None})
        raise
    except Exception:
        pull_state.update({"in_progress": False, "status": "error", "error": "Model download failed."})


@router.get("/admin/models")
async def admin_list_models(request: Request, session: dict = Depends(require_admin_session)):
    disk = shutil.disk_usage(str(config.get_data_dir()))
    free_gb = round(disk.free / (1024**3), 2)
    if config.ENGINE_MODE == "vllm":
        backend = select_backend()
        try:
            resp = await request.app.state.http_client.get(f"{backend}/v1/models", headers=backend_headers(), timeout=8.0)
            resp.raise_for_status()
            cleaned = [{"name": m.get("id"), "size_gb": "GPU VRAM", "modified_at": "vLLM Active"} for m in resp.json().get("data", [])]
            return {"models": cleaned, "pull_state": pull_state, "free_disk_gb": free_gb, "engine_mode": "vllm", "backend_nodes": len(config.BACKEND_URLS)}
        except Exception:
            return {"models": [], "pull_state": pull_state, "free_disk_gb": free_gb, "engine_mode": "vllm", "backend_nodes": len(config.BACKEND_URLS), "ollama_error": "vLLM loading or unavailable."}
    try:
        resp = await request.app.state.http_client.get(f"{config.OLLAMA_BASE_URL}/api/tags")
        resp.raise_for_status()
        models = resp.json().get("models", [])
    except Exception:
        return {"models": [], "pull_state": pull_state, "free_disk_gb": free_gb, "engine_mode": "ollama", "ollama_error": "Ollama engine is unreachable."}
    cleaned = [{"name": m.get("name"), "size_gb": round(m.get("size", 0) / (1024**3), 2), "modified_at": m.get("modified_at")} for m in models]
    return {"models": cleaned, "pull_state": pull_state, "free_disk_gb": free_gb, "engine_mode": "ollama"}


@router.post("/admin/models/pull")
async def admin_pull_model(request: Request, payload: ModelActionRequest, session: dict = Depends(require_admin_csrf)):
    if config.ENGINE_MODE == "vllm":
        raise HTTPException(status_code=400, detail="In vLLM GPU mode, change VLLM_MODEL in .env and restart docker-compose.vllm.yml.")
    try:
        model_name = normalize_and_validate_model(payload.model)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    free_gb = shutil.disk_usage(str(config.get_data_dir())).free / (1024**3)
    if free_gb < config.MIN_FREE_DISK_GB:
        raise HTTPException(status_code=400, detail=f"Low disk space ({free_gb:.1f} GB free). At least {config.MIN_FREE_DISK_GB} GB required.")
    async with pull_lock:
        if pull_state["in_progress"]:
            raise HTTPException(status_code=409, detail=f"Already pulling {pull_state['model']}.")
        pull_state.update({"in_progress": True, "model": model_name, "status": "starting download...", "percent": 0, "error": None})
        request.app.state.pull_task = asyncio.create_task(_background_pull_model(request.app.state.http_client, model_name))
    return {"ok": True, "model": model_name}


@router.post("/admin/models/unload")
async def admin_unload_model(request: Request, payload: ModelActionRequest, session: dict = Depends(require_admin_csrf)):
    if config.ENGINE_MODE == "vllm":
        raise HTTPException(status_code=400, detail="Unload is only supported in Ollama mode.")
    try:
        model_name = normalize_and_validate_model(payload.model)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    resp = await request.app.state.http_client.post(f"{config.OLLAMA_BASE_URL}/api/generate", json={"model": model_name, "keep_alive": 0})
    if resp.status_code != 200:
        raise HTTPException(status_code=400, detail="Failed to unload model from memory.")
    return {"ok": True}


@router.post("/admin/models/delete")
async def admin_delete_model(request: Request, payload: ModelActionRequest, session: dict = Depends(require_admin_csrf)):
    if config.ENGINE_MODE == "vllm":
        raise HTTPException(status_code=400, detail="Models are managed via VLLM_MODEL in vLLM mode.")
    try:
        model_name = normalize_and_validate_model(payload.model)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    resp = await request.app.state.http_client.request("DELETE", f"{config.OLLAMA_BASE_URL}/api/delete", json={"model": model_name})
    if resp.status_code != 200:
        raise HTTPException(status_code=400, detail="Failed to delete model from Ollama.")
    return {"ok": True}
