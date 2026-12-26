import json

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import FileResponse

from database import (
    delete_conversation,
    delete_messages_from,
    get_conversation,
    list_conversations,
    rename_conversation,
    update_message_content,
)
from deps import require_admin_csrf, require_admin_session
from schemas import EditMessageRequest, RenameConversationRequest, TtsRequest
from services.files import cleanup_stored_uploads, resolve_stored_upload
from services.inference import synthesize_tts_audio

router = APIRouter()


@router.post("/admin/tts")
async def admin_text_to_speech(payload: TtsRequest, session: dict = Depends(require_admin_csrf)):
    try:
        audio_bytes = await synthesize_tts_audio(payload.text)
        return Response(content=audio_bytes, media_type="audio/mpeg")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception:
        raise HTTPException(status_code=502, detail="Neural TTS service is currently unavailable.")


@router.get("/admin/uploads/{stored_name}")
async def admin_get_uploaded_file(stored_name: str, session: dict = Depends(require_admin_session)):
    path = resolve_stored_upload(stored_name)
    if not path:
        raise HTTPException(status_code=404, detail="Uploaded file not found.")
    return FileResponse(path=path, headers={"Cache-Control": "private, max-age=86400"})


@router.get("/admin/conversations")
async def admin_list_conversations(session: dict = Depends(require_admin_session)):
    return {"conversations": list_conversations()}


@router.get("/admin/conversations/{conv_id}")
async def admin_get_conversation(conv_id: int, session: dict = Depends(require_admin_session)):
    conv = get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    for m in conv["messages"]:
        m.pop("attachment_context", None)
        stored = m.pop("attachment_stored_name", None)
        m.pop("attachment_mime", None)
        m["attachment_url"] = f"/admin/uploads/{stored}" if stored else None
    return conv


@router.post("/admin/conversations/{conv_id}/rename")
async def admin_rename_conversation(conv_id: int, payload: RenameConversationRequest, session: dict = Depends(require_admin_csrf)):
    clean_title = " ".join(payload.title.split())[:80]
    if not clean_title:
        raise HTTPException(status_code=400, detail="Title cannot be empty.")
    if not rename_conversation(conv_id, clean_title):
        raise HTTPException(status_code=404, detail="Conversation not found.")
    return {"ok": True, "title": clean_title}


@router.get("/admin/conversations/{conv_id}/export")
async def admin_export_conversation(conv_id: int, format: str = "md", session: dict = Depends(require_admin_session)):
    conv = get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    if format.lower() == "json":
        for m in conv["messages"]:
            m.pop("attachment_context", None)
            m.pop("attachment_stored_name", None)
        return Response(
            content=json.dumps(conv, ensure_ascii=False, indent=2),
            media_type="application/json; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="farid-ai-chat-{conv_id}.json"'},
        )
    lines = [f"# {conv['title']}", f"Model: {conv['model']}", ""]
    if conv.get("system_prompt"):
        lines.extend([f"**System Prompt:** {conv['system_prompt']}", ""])
    for m in conv["messages"]:
        who = "You" if m["role"] == "user" else conv["model"]
        att = f" [Attachment: {m['attachment_name']}]" if m.get("attachment_name") else ""
        lines.extend([f"### {who}{att}", m["content"], ""])
    return Response(
        content="\n".join(lines),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="farid-ai-chat-{conv_id}.md"'},
    )


@router.delete("/admin/conversations/{conv_id}")
async def admin_delete_conversation(conv_id: int, session: dict = Depends(require_admin_csrf)):
    deleted, files = delete_conversation(conv_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    cleanup_stored_uploads(files)
    return {"ok": True}


@router.put("/admin/conversations/{conv_id}/messages/{msg_id}")
async def admin_edit_message(
    conv_id: int,
    msg_id: int,
    payload: EditMessageRequest,
    session: dict = Depends(require_admin_csrf),
):
    conv = get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    target = next((m for m in conv["messages"] if m["id"] == msg_id), None)
    if not target or target["role"] != "user":
        raise HTTPException(status_code=404, detail="Editable user message not found.")
    clean = payload.content.strip()
    if not clean:
        raise HTTPException(status_code=400, detail="Message content cannot be empty.")
    update_message_content(conv_id, msg_id, clean)
    removed_files = delete_messages_from(conv_id, msg_id, inclusive=False)
    cleanup_stored_uploads(removed_files)
    return {"ok": True}


@router.delete("/admin/conversations/{conv_id}/messages/{msg_id}")
async def admin_delete_message(conv_id: int, msg_id: int, session: dict = Depends(require_admin_csrf)):
    conv = get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    if not any(m["id"] == msg_id for m in conv["messages"]):
        raise HTTPException(status_code=404, detail="Message not found.")
    removed_files = delete_messages_from(conv_id, msg_id, inclusive=True)
    cleanup_stored_uploads(removed_files)
    return {"ok": True}
