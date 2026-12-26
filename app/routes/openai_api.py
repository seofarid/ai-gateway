import secrets
import time

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse

import config
from deps import enforce_inference_quota, record_api_usage, require_api_key
from security import is_model_allowed
from services.inference import (
    extract_usage_from_response,
    proxy_json_with_failover,
    stream_openai_with_failover,
    supports_reasoning_effort,
    validate_model_for_engine,
)
from services.telemetry import backend_headers, get_backend_cluster_snapshot, select_backend

router = APIRouter()


@router.get("/health")
@router.get("/healthz")
async def health_check():
    cluster = get_backend_cluster_snapshot()
    healthy = sum(1 for node in cluster if node["healthy"])
    return {
        "status": "ok",
        "engine": config.ENGINE_MODE,
        "backends_healthy": healthy,
        "backends_total": len(cluster),
    }


@router.get("/v1/models")
async def openai_list_models(request: Request, key_row: dict = Depends(require_api_key)):
    backend_url = select_backend()
    try:
        resp = await request.app.state.http_client.get(f"{backend_url}/v1/models", headers=backend_headers())
    except Exception:
        raise HTTPException(status_code=502, detail="Inference engine unavailable")
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail="Inference engine unavailable")
    data = resp.json()
    allowed = key_row["allowed_model"]
    if allowed != "*":
        data["data"] = [m for m in data.get("data", []) if is_model_allowed(allowed, m.get("id", ""))]
    return data


@router.get("/v1/models/{model_id:path}")
async def openai_get_model(model_id: str, request: Request, key_row: dict = Depends(require_api_key)):
    try:
        requested = validate_model_for_engine(model_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not is_model_allowed(key_row["allowed_model"], requested):
        raise HTTPException(status_code=403, detail="This API key is not authorized for the requested model")

    backend_url = select_backend()
    try:
        resp = await request.app.state.http_client.get(f"{backend_url}/v1/models", headers=backend_headers())
    except Exception:
        raise HTTPException(status_code=502, detail="Inference engine unavailable")
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail="Inference engine unavailable")
    models = resp.json().get("data", [])
    match = next((m for m in models if is_model_allowed(m.get("id", ""), requested)), None)
    if not match:
        raise HTTPException(status_code=404, detail="Model not found")
    return match


async def _parse_and_authorize_openai_body(request: Request, key_row: dict) -> tuple[dict, str]:
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")
    if not isinstance(body, dict) or not isinstance(body.get("model"), str):
        raise HTTPException(status_code=400, detail="Field 'model' is required")
    try:
        requested_model = validate_model_for_engine(body["model"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not is_model_allowed(key_row["allowed_model"], requested_model):
        raise HTTPException(status_code=403, detail="This API key is not authorized for the requested model")
    enforce_inference_quota(key_row)
    body["model"] = requested_model
    return body, requested_model


@router.post("/v1/chat/completions")
async def openai_chat_completions(request: Request, key_row: dict = Depends(require_api_key)):
    body, requested_model = await _parse_and_authorize_openai_body(request, key_row)
    req_id = f"req_{secrets.token_hex(8)}"

    auto_injected_effort = False
    if supports_reasoning_effort(requested_model) and "reasoning_effort" not in body and "reasoning" not in body:
        body["reasoning_effort"] = "none"
        auto_injected_effort = True

    if body.get("stream") is True:
        def _on_stream_done(status_code: int, latency_ms: int, pt: int, ct: int) -> None:
            record_api_usage(
                key_row=key_row,
                endpoint="/v1/chat/completions",
                model=requested_model,
                status_code=status_code,
                latency_ms=latency_ms,
                prompt_tokens=pt,
                completion_tokens=ct,
                is_stream=True,
            )

        return StreamingResponse(
            stream_openai_with_failover(
                request.app.state.http_client,
                "/v1/chat/completions",
                body,
                auto_injected_effort,
                on_complete=_on_stream_done,
            ),
            media_type="text/event-stream",
            headers={
                "X-Engine-Mode": config.ENGINE_MODE,
                "X-Request-Id": req_id,
                "Cache-Control": "no-cache, no-transform",
                "X-Accel-Buffering": "no",
            },
        )

    started = time.perf_counter()
    try:
        resp, latency_ms = await proxy_json_with_failover(
            request.app.state.http_client,
            "/v1/chat/completions",
            body,
            allow_reasoning_fallback=auto_injected_effort,
        )
    except Exception:
        latency_ms = int((time.perf_counter() - started) * 1000)
        record_api_usage(key_row, "/v1/chat/completions", requested_model, 502, latency_ms)
        raise HTTPException(status_code=502, detail="Inference backend unavailable")

    pt, ct = 0, 0
    if resp.status_code == 200:
        try:
            pt, ct = extract_usage_from_response(resp.json())
        except Exception:
            pass
    record_api_usage(key_row, "/v1/chat/completions", requested_model, resp.status_code, latency_ms, pt, ct, False)
    return Response(
        content=resp.content,
        status_code=resp.status_code,
        media_type="application/json",
        headers={"X-Engine-Mode": config.ENGINE_MODE, "X-Request-Id": req_id},
    )


@router.post("/v1/completions")
async def openai_completions(request: Request, key_row: dict = Depends(require_api_key)):
    body, requested_model = await _parse_and_authorize_openai_body(request, key_row)
    req_id = f"req_{secrets.token_hex(8)}"

    if body.get("stream") is True:
        def _on_done(status_code: int, latency_ms: int, pt: int, ct: int) -> None:
            record_api_usage(key_row, "/v1/completions", requested_model, status_code, latency_ms, pt, ct, True)

        return StreamingResponse(
            stream_openai_with_failover(
                request.app.state.http_client,
                "/v1/completions",
                body,
                False,
                on_complete=_on_done,
            ),
            media_type="text/event-stream",
            headers={
                "X-Engine-Mode": config.ENGINE_MODE,
                "X-Request-Id": req_id,
                "Cache-Control": "no-cache, no-transform",
                "X-Accel-Buffering": "no",
            },
        )

    started = time.perf_counter()
    try:
        resp, latency_ms = await proxy_json_with_failover(request.app.state.http_client, "/v1/completions", body)
    except Exception:
        latency_ms = int((time.perf_counter() - started) * 1000)
        record_api_usage(key_row, "/v1/completions", requested_model, 502, latency_ms)
        raise HTTPException(status_code=502, detail="Inference backend unavailable")

    pt, ct = 0, 0
    if resp.status_code == 200:
        try:
            pt, ct = extract_usage_from_response(resp.json())
        except Exception:
            pass
    record_api_usage(key_row, "/v1/completions", requested_model, resp.status_code, latency_ms, pt, ct, False)
    return Response(
        content=resp.content,
        status_code=resp.status_code,
        media_type="application/json",
        headers={"X-Engine-Mode": config.ENGINE_MODE, "X-Request-Id": req_id},
    )


@router.post("/v1/embeddings")
async def openai_embeddings(request: Request, key_row: dict = Depends(require_api_key)):
    body, requested_model = await _parse_and_authorize_openai_body(request, key_row)
    req_id = f"req_{secrets.token_hex(8)}"
    started = time.perf_counter()
    try:
        resp, latency_ms = await proxy_json_with_failover(request.app.state.http_client, "/v1/embeddings", body)
    except Exception:
        latency_ms = int((time.perf_counter() - started) * 1000)
        record_api_usage(key_row, "/v1/embeddings", requested_model, 502, latency_ms)
        raise HTTPException(status_code=502, detail="Inference backend unavailable")

    pt, ct = 0, 0
    if resp.status_code == 200:
        try:
            pt, ct = extract_usage_from_response(resp.json())
        except Exception:
            pass
    record_api_usage(key_row, "/v1/embeddings", requested_model, resp.status_code, latency_ms, pt, ct, False)
    return Response(
        content=resp.content,
        status_code=resp.status_code,
        media_type="application/json",
        headers={"X-Engine-Mode": config.ENGINE_MODE, "X-Request-Id": req_id},
    )
