import asyncio
import json
from datetime import datetime

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse

import config
from database import (
    add_chat_message,
    create_conversation,
    delete_messages_from,
    get_conversation,
    update_conversation_meta,
)
from deps import require_admin_csrf
from routes.chat_history_api import router as chat_history_router
from services.files import cleanup_stored_uploads, load_stored_image_data_uri, parse_uploaded_file
from services.inference import supports_reasoning_effort, validate_model_for_engine
from services.telemetry import backend_headers, backend_inflight, mark_backend_healthy, mark_backend_unhealthy, select_backend
from tools import lookup_verified_quran, search_live_web

router = APIRouter()
router.include_router(chat_history_router)


def _build_llm_messages(
    history_messages: list[dict],
    effective_system: str,
    current_user_msg: str | None = None,
    current_image_uri: str | None = None,
    current_att_ctx: str | None = None,
) -> list[dict]:
    attach_indices = [i for i, m in enumerate(history_messages) if m.get("attachment_context")]
    keep_attach_set = set(attach_indices[-config.MAX_HISTORY_ATTACHMENTS:]) if not current_att_ctx else set(attach_indices[-1:])

    img_indices = [i for i, m in enumerate(history_messages) if m.get("attachment_stored_name")]
    keep_img_set = set(img_indices[-config.MAX_HISTORY_IMAGES:])

    messages_payload: list[dict] = [{"role": "system", "content": effective_system}]
    for idx, msg in enumerate(history_messages):
        hist_text = msg["content"]
        if msg.get("attachment_context") and idx in keep_attach_set:
            hist_text = f"{msg['attachment_context']}\n\n{hist_text}"
        elif msg.get("attachment_name") and not msg.get("attachment_stored_name"):
            hist_text = f"[Previously attached file: {msg['attachment_name']}]\n{hist_text}"

        if msg.get("role") == "user" and msg.get("attachment_stored_name") and idx in keep_img_set:
            uri = load_stored_image_data_uri(msg.get("attachment_stored_name"), msg.get("attachment_mime"))
            if uri:
                messages_payload.append(
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": hist_text},
                            {"type": "image_url", "image_url": {"url": uri}},
                        ],
                    }
                )
                continue

        messages_payload.append({"role": msg["role"], "content": hist_text})

    if current_user_msg is not None:
        if current_image_uri:
            messages_payload.append(
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": current_user_msg},
                        {"type": "image_url", "image_url": {"url": current_image_uri}},
                    ],
                }
            )
        elif current_att_ctx:
            messages_payload.append({"role": "user", "content": f"{current_att_ctx}\n\n{current_user_msg}"})
        else:
            messages_payload.append({"role": "user", "content": current_user_msg})

    return messages_payload


def _stream_playground_response(
    request: Request,
    conv_id: int,
    inference_payload: dict,
    verified_prefix: str = "",
    web_sources_footer: str = "",
):
    backend_url = select_backend()

    async def stream_and_persist():
        assistant_parts: list[str] = []
        text_buffer = ""
        queue: asyncio.Queue = asyncio.Queue(maxsize=256)
        backend_inflight[backend_url] = backend_inflight.get(backend_url, 0) + 1

        def _extract_delta(raw_line: str) -> None:
            line = raw_line.strip()
            if not line.startswith("data:"):
                return
            data_str = line[5:].strip()
            if data_str == "[DONE]":
                return
            try:
                delta_obj = json.loads(data_str).get("choices", [{}])[0].get("delta", {})
                delta = delta_obj.get("content", "")
                if delta:
                    assistant_parts.append(delta)
            except Exception:
                pass

        async def _producer():
            try:
                current_payload = dict(inference_payload)
                async with request.app.state.http_client.stream(
                    "POST",
                    f"{backend_url}/v1/chat/completions",
                    json=current_payload,
                    headers=backend_headers(),
                ) as resp:
                    if resp.status_code == 400 and "reasoning_effort" in current_payload:
                        await resp.aread()
                        current_payload.pop("reasoning_effort", None)
                        async with request.app.state.http_client.stream(
                            "POST",
                            f"{backend_url}/v1/chat/completions",
                            json=current_payload,
                            headers=backend_headers(),
                        ) as retry_resp:
                            if retry_resp.status_code != 200:
                                await queue.put(f"data: {json.dumps({'error': (await retry_resp.aread()).decode('utf-8', errors='replace')})}\n\n".encode("utf-8"))
                                return
                            mark_backend_healthy(backend_url)
                            async for chunk in retry_resp.aiter_bytes():
                                await queue.put(chunk)
                    elif resp.status_code != 200:
                        await queue.put(f"data: {json.dumps({'error': (await resp.aread()).decode('utf-8', errors='replace')})}\n\n".encode("utf-8"))
                        return
                    else:
                        mark_backend_healthy(backend_url)
                        async for chunk in resp.aiter_bytes():
                            await queue.put(chunk)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                mark_backend_unhealthy(backend_url, str(exc))
                await queue.put(f"data: {json.dumps({'error': 'Inference backend unreachable.'})}\n\n".encode("utf-8"))
            finally:
                await queue.put(None)

        producer_task = asyncio.create_task(_producer())
        try:
            yield b": connected\n\n"
            if verified_prefix:
                assistant_parts.append(verified_prefix)
                yield f"data: {json.dumps({'choices': [{'delta': {'content': verified_prefix}}]})}\n\n".encode("utf-8")
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=3.0)
                except asyncio.TimeoutError:
                    yield b": ping\n\n"
                    continue
                if item is None:
                    break
                yield item
                text_buffer += item.decode("utf-8", errors="replace")
                while "\n" in text_buffer:
                    line, text_buffer = text_buffer.split("\n", 1)
                    _extract_delta(line)
            if web_sources_footer and assistant_parts:
                assistant_parts.append(web_sources_footer)
                yield f"data: {json.dumps({'choices': [{'delta': {'content': web_sources_footer}}]})}\n\n".encode("utf-8")
        finally:
            if not producer_task.done():
                producer_task.cancel()
                try:
                    await producer_task
                except (asyncio.CancelledError, Exception):
                    pass
            backend_inflight[backend_url] = max(0, backend_inflight.get(backend_url, 1) - 1)
            if text_buffer.strip():
                _extract_delta(text_buffer)
            full_reply = "".join(assistant_parts)
            if full_reply.strip():
                add_chat_message(conv_id, "assistant", full_reply)

    return StreamingResponse(
        stream_and_persist(),
        media_type="text/event-stream",
        headers={
            "X-Conversation-Id": str(conv_id),
            "X-Engine-Mode": config.ENGINE_MODE,
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/admin/conversations/{conv_id}/regenerate")
async def admin_regenerate_last(
    request: Request,
    conv_id: int,
    model: str = Form(..., min_length=1, max_length=200),
    system_prompt: str = Form("", max_length=8000),
    temperature: float = Form(0.7, ge=0.0, le=2.0),
    max_tokens: int = Form(2048, ge=16, le=8192),
    top_p: float = Form(0.95, gt=0.0, le=1.0),
    thinking: bool = Form(False),
    quran_lookup: bool = Form(True),
    web_search: bool = Form(False),
    session: dict = Depends(require_admin_csrf),
):
    try:
        model_name = validate_model_for_engine(model)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    conv = get_conversation(conv_id)
    if not conv or not conv["messages"]:
        raise HTTPException(status_code=404, detail="Conversation has no messages.")

    msgs = conv["messages"]
    if msgs[-1]["role"] == "assistant":
        removed_files = delete_messages_from(conv_id, msgs[-1]["id"], inclusive=True)
        cleanup_stored_uploads(removed_files)
        msgs = msgs[:-1]

    if not msgs or msgs[-1]["role"] != "user":
        raise HTTPException(status_code=400, detail="No user message available to regenerate.")

    user_system = system_prompt.strip()
    update_conversation_meta(conv_id, model=model_name, system_prompt=user_system)

    today_str = datetime.now(config.BD_TZ).strftime("%Y-%m-%d")
    effective_system = f"Today's date is {today_str}."
    if user_system:
        effective_system = f"{effective_system}\n{user_system}"

    last_user = msgs[-1]
    verified_prefix = ""
    web_sources_footer = ""
    has_att = bool(last_user.get("attachment_stored_name") or last_user.get("attachment_context"))
    if quran_lookup and not has_att:
        q_res = await lookup_verified_quran(request.app.state.http_client, last_user["content"])
        if q_res:
            verified_prefix = q_res["verified_markdown"]
            effective_system = f"{effective_system}\n\n{q_res['context']}"
    if web_search and not verified_prefix and not has_att:
        w_res = await search_live_web(last_user["content"], max_results=5)
        if w_res:
            effective_system = f"{effective_system}\n\n{w_res['context']}"
            web_sources_footer = w_res["sources_markdown"]

    messages_payload = _build_llm_messages(msgs[-config.MAX_HISTORY_MESSAGES:], effective_system)
    inference_payload: dict = {
        "model": model_name,
        "messages": messages_payload,
        "stream": True,
        "temperature": temperature,
        "top_p": top_p,
        "max_tokens": max_tokens,
    }
    if supports_reasoning_effort(model_name):
        inference_payload["reasoning_effort"] = "medium" if thinking else "none"

    return _stream_playground_response(
        request=request,
        conv_id=conv_id,
        inference_payload=inference_payload,
        verified_prefix=verified_prefix,
        web_sources_footer=web_sources_footer,
    )


@router.post("/admin/chat")
async def admin_playground_chat(
    request: Request,
    conversation_id: int | None = Form(default=None),
    model: str = Form(..., min_length=1, max_length=200),
    message: str = Form("", max_length=16000),
    system_prompt: str = Form("", max_length=8000),
    temperature: float = Form(0.7, ge=0.0, le=2.0),
    max_tokens: int = Form(2048, ge=16, le=8192),
    top_p: float = Form(0.95, gt=0.0, le=1.0),
    thinking: bool = Form(False),
    quran_lookup: bool = Form(True),
    web_search: bool = Form(False),
    file: UploadFile | None = File(default=None),
    session: dict = Depends(require_admin_csrf),
):
    try:
        model_name = validate_model_for_engine(model)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    clean_msg = message.strip()
    attachment_name: str | None = None
    image_data_uri: str | None = None
    attachment_context: str | None = None
    stored_name: str | None = None
    stored_mime: str | None = None

    if file is not None and file.filename:
        attachment_name, image_data_uri, attachment_context, stored_name, stored_mime = await parse_uploaded_file(file)
    if not clean_msg and not attachment_name:
        raise HTTPException(status_code=400, detail="Please enter a message or attach a file.")

    display_msg = clean_msg or f"Please analyze this uploaded file ({attachment_name})."
    user_system = system_prompt.strip()
    history_messages: list[dict] = []

    if conversation_id is None:
        title = " ".join(display_msg.split())[:48] or "New Chat"
        conv_id = create_conversation(title=title, model=model_name, system_prompt=user_system)
    else:
        existing = get_conversation(conversation_id)
        if not existing:
            if stored_name:
                cleanup_stored_uploads([stored_name])
            raise HTTPException(status_code=404, detail="Conversation not found.")
        conv_id = conversation_id
        history_messages = existing["messages"][-config.MAX_HISTORY_MESSAGES:]
        update_conversation_meta(conv_id, model=model_name, system_prompt=user_system)

    add_chat_message(
        conv_id,
        "user",
        display_msg,
        attachment_name=attachment_name,
        attachment_context=attachment_context,
        attachment_stored_name=stored_name,
        attachment_mime=stored_mime,
    )

    today_str = datetime.now(config.BD_TZ).strftime("%Y-%m-%d")
    effective_system = f"Today's date is {today_str}."
    if user_system:
        effective_system = f"{effective_system}\n{user_system}"

    verified_prefix = ""
    web_sources_footer = ""
    if quran_lookup and not image_data_uri and not attachment_context:
        q_res = await lookup_verified_quran(request.app.state.http_client, display_msg)
        if q_res:
            verified_prefix = q_res["verified_markdown"]
            effective_system = f"{effective_system}\n\n{q_res['context']}"
    if web_search and not verified_prefix and not image_data_uri and not attachment_context:
        w_res = await search_live_web(display_msg, max_results=5)
        if w_res:
            effective_system = f"{effective_system}\n\n{w_res['context']}"
            web_sources_footer = w_res["sources_markdown"]

    messages_payload = _build_llm_messages(
        history_messages,
        effective_system,
        current_user_msg=display_msg,
        current_image_uri=image_data_uri,
        current_att_ctx=attachment_context,
    )

    inference_payload: dict = {
        "model": model_name,
        "messages": messages_payload,
        "stream": True,
        "temperature": temperature,
        "top_p": top_p,
        "max_tokens": max_tokens,
    }
    if supports_reasoning_effort(model_name):
        inference_payload["reasoning_effort"] = "medium" if thinking else "none"

    return _stream_playground_response(
        request=request,
        conv_id=conv_id,
        inference_payload=inference_payload,
        verified_prefix=verified_prefix,
        web_sources_footer=web_sources_footer,
    )
