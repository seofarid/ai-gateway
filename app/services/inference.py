import asyncio
import json
import re
import time

import edge_tts
import httpx

import config
from security import normalize_and_validate_model, validate_vllm_model_id
from services.telemetry import (
    backend_headers,
    backend_inflight,
    mark_backend_healthy,
    mark_backend_unhealthy,
    ordered_backends,
)


def validate_model_for_engine(raw_model: str) -> str:
    if config.ENGINE_MODE == "vllm":
        return validate_vllm_model_id(raw_model)
    return normalize_and_validate_model(raw_model)


def supports_reasoning_effort(model_name: str) -> bool:
    if config.ENGINE_MODE == "vllm":
        return False
    lower = model_name.lower()
    return any(tag in lower for tag in ("gemma4", "gemma-4", "qwen3"))


def clean_text_for_tts(raw_text: str) -> str:
    cleaned = re.sub(r"```[\s\S]*?```", " ", raw_text)
    cleaned = re.sub(r"<think>[\s\S]*?</think>", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"[`*_#>\[\]|~]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:2500]


async def synthesize_tts_audio(text: str) -> bytes:
    clean_text = clean_text_for_tts(text)
    if not clean_text:
        raise ValueError("No speakable text found.")
    voice = "bn-BD-NabanitaNeural" if re.search(r"[\u0980-\u09FF]", clean_text) else "en-US-AriaNeural"
    communicate = edge_tts.Communicate(clean_text, voice)
    audio_parts = [chunk["data"] async for chunk in communicate.stream() if chunk.get("type") == "audio"]
    audio_bytes = b"".join(audio_parts)
    if not audio_bytes:
        raise RuntimeError("Empty audio response")
    return audio_bytes


def extract_usage_from_response(payload: dict) -> tuple[int, int]:
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return 0, 0
    prompt_t = int(usage.get("prompt_tokens") or 0)
    comp_t = int(usage.get("completion_tokens") or 0)
    return max(0, prompt_t), max(0, comp_t)


async def proxy_json_with_failover(
    http_client: httpx.AsyncClient,
    endpoint_path: str,
    body: dict,
    allow_reasoning_fallback: bool = False,
) -> tuple[httpx.Response, int]:
    candidates = ordered_backends()
    last_exc: Exception | None = None
    last_resp: httpx.Response | None = None

    for idx, backend_url in enumerate(candidates):
        backend_inflight[backend_url] = backend_inflight.get(backend_url, 0) + 1
        started = time.perf_counter()
        try:
            payload = dict(body)
            resp = await http_client.post(f"{backend_url}{endpoint_path}", json=payload, headers=backend_headers())
            if resp.status_code == 400 and allow_reasoning_fallback and "reasoning_effort" in payload:
                payload.pop("reasoning_effort", None)
                resp = await http_client.post(f"{backend_url}{endpoint_path}", json=payload, headers=backend_headers())
            latency_ms = int((time.perf_counter() - started) * 1000)
            if resp.status_code >= 500 and idx + 1 < len(candidates):
                mark_backend_unhealthy(backend_url, f"HTTP {resp.status_code}")
                last_resp = resp
                continue
            if resp.status_code < 500:
                mark_backend_healthy(backend_url, latency_ms=latency_ms)
            return resp, latency_ms
        except Exception as exc:
            last_exc = exc
            mark_backend_unhealthy(backend_url, str(exc))
            if idx + 1 < len(candidates):
                continue
        finally:
            backend_inflight[backend_url] = max(0, backend_inflight.get(backend_url, 1) - 1)

    if last_resp is not None:
        return last_resp, 0
    raise RuntimeError(str(last_exc or "All inference backends unavailable"))


async def stream_openai_with_failover(
    http_client: httpx.AsyncClient,
    endpoint_path: str,
    body: dict,
    allow_reasoning_fallback: bool,
    on_complete=None,
):
    candidates = ordered_backends()
    queue: asyncio.Queue = asyncio.Queue(maxsize=256)
    usage_totals = {"prompt": 0, "completion": 0, "status": 200}
    started = time.perf_counter()
    active_backend = candidates[0]

    def _inspect_sse_chunk(raw_bytes: bytes) -> None:
        text = raw_bytes.decode("utf-8", errors="ignore")
        for line in text.splitlines():
            trimmed = line.strip()
            if not trimmed.startswith("data:"):
                continue
            data_str = trimmed[5:].strip()
            if data_str == "[DONE]":
                continue
            try:
                parsed = json.loads(data_str)
                pt, ct = extract_usage_from_response(parsed)
                if pt or ct:
                    usage_totals["prompt"] = max(usage_totals["prompt"], pt)
                    usage_totals["completion"] = max(usage_totals["completion"], ct)
            except Exception:
                pass

    async def _producer():
        nonlocal active_backend
        for idx, backend_url in enumerate(candidates):
            active_backend = backend_url
            backend_inflight[backend_url] = backend_inflight.get(backend_url, 0) + 1
            emitted_any = False
            try:
                req_body = dict(body)
                if "stream_options" not in req_body and endpoint_path == "/v1/chat/completions":
                    req_body["stream_options"] = {"include_usage": True}
                async with http_client.stream("POST", f"{backend_url}{endpoint_path}", json=req_body, headers=backend_headers()) as resp:
                    if resp.status_code == 400 and ("stream_options" in req_body or (allow_reasoning_fallback and "reasoning_effort" in req_body)):
                        await resp.aread()
                        retry_body = dict(body)
                        retry_body.pop("reasoning_effort", None)
                        retry_body.pop("stream_options", None)
                        async with http_client.stream("POST", f"{backend_url}{endpoint_path}", json=retry_body, headers=backend_headers()) as retry_resp:
                            if retry_resp.status_code != 200:
                                usage_totals["status"] = retry_resp.status_code
                                err_txt = (await retry_resp.aread()).decode("utf-8", errors="replace")
                                await queue.put(f"data: {json.dumps({'error': err_txt})}\n\n".encode("utf-8"))
                                return
                            mark_backend_healthy(backend_url)
                            async for chunk in retry_resp.aiter_bytes():
                                emitted_any = True
                                _inspect_sse_chunk(chunk)
                                await queue.put(chunk)
                        return

                    if resp.status_code >= 500 and idx + 1 < len(candidates):
                        await resp.aread()
                        mark_backend_unhealthy(backend_url, f"HTTP {resp.status_code}")
                        continue

                    if resp.status_code != 200:
                        usage_totals["status"] = resp.status_code
                        err_txt = (await resp.aread()).decode("utf-8", errors="replace")
                        await queue.put(f"data: {json.dumps({'error': err_txt})}\n\n".encode("utf-8"))
                        return

                    mark_backend_healthy(backend_url)
                    async for chunk in resp.aiter_bytes():
                        emitted_any = True
                        _inspect_sse_chunk(chunk)
                        await queue.put(chunk)
                    return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                mark_backend_unhealthy(backend_url, str(exc))
                if not emitted_any and idx + 1 < len(candidates):
                    continue
                usage_totals["status"] = 502
                await queue.put(f"data: {json.dumps({'error': 'Inference backend connection error'})}\n\n".encode("utf-8"))
                return
            finally:
                backend_inflight[backend_url] = max(0, backend_inflight.get(backend_url, 1) - 1)
        await queue.put(None)

    async def _run_producer():
        try:
            await _producer()
        finally:
            await queue.put(None)

    producer_task = asyncio.create_task(_run_producer())
    try:
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=3.0)
            except asyncio.TimeoutError:
                yield b": ping\n\n"
                continue
            if item is None:
                break
            yield item
    finally:
        if not producer_task.done():
            producer_task.cancel()
            try:
                await producer_task
            except (asyncio.CancelledError, Exception):
                pass
        latency_ms = int((time.perf_counter() - started) * 1000)
        if on_complete is not None:
            on_complete(
                usage_totals["status"],
                latency_ms,
                usage_totals["prompt"],
                usage_totals["completion"],
            )
