from db.core import get_db, utc_now


def list_conversations(limit: int = 100) -> list[dict]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, title, model, system_prompt, created_at, updated_at FROM conversations ORDER BY updated_at DESC, id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


def create_conversation(title: str, model: str, system_prompt: str = "") -> int:
    now = utc_now()
    with get_db() as conn:
        cursor = conn.execute(
            "INSERT INTO conversations (title, model, system_prompt, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (title, model, system_prompt, now, now),
        )
        return int(cursor.lastrowid)


def get_conversation(conv_id: int) -> dict | None:
    with get_db() as conn:
        conv = conn.execute(
            "SELECT id, title, model, system_prompt, created_at, updated_at FROM conversations WHERE id = ?",
            (conv_id,),
        ).fetchone()
        if not conv:
            return None
        msgs = conn.execute(
            """
            SELECT id, role, content, attachment_name, attachment_context,
                   attachment_stored_name, attachment_mime, created_at
            FROM chat_messages
            WHERE conversation_id = ?
            ORDER BY id ASC
            """,
            (conv_id,),
        ).fetchall()
        result = dict(conv)
        result["messages"] = [dict(m) for m in msgs]
        return result


def update_conversation_meta(conv_id: int, model: str, system_prompt: str) -> None:
    with get_db() as conn:
        conn.execute(
            "UPDATE conversations SET model = ?, system_prompt = ?, updated_at = ? WHERE id = ?",
            (model, system_prompt, utc_now(), conv_id),
        )


def rename_conversation(conv_id: int, title: str) -> bool:
    with get_db() as conn:
        cursor = conn.execute(
            "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
            (title, utc_now(), conv_id),
        )
        return cursor.rowcount > 0


def add_chat_message(
    conv_id: int,
    role: str,
    content: str,
    attachment_name: str | None = None,
    attachment_context: str | None = None,
    attachment_stored_name: str | None = None,
    attachment_mime: str | None = None,
) -> int:
    now = utc_now()
    with get_db() as conn:
        cursor = conn.execute(
            """
            INSERT INTO chat_messages (
                conversation_id, role, content, attachment_name,
                attachment_context, attachment_stored_name, attachment_mime, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                conv_id,
                role,
                content,
                attachment_name,
                attachment_context,
                attachment_stored_name,
                attachment_mime,
                now,
            ),
        )
        conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (now, conv_id))
        return int(cursor.lastrowid)


def update_message_content(conv_id: int, msg_id: int, content: str) -> bool:
    with get_db() as conn:
        cursor = conn.execute(
            "UPDATE chat_messages SET content = ? WHERE id = ? AND conversation_id = ?",
            (content, msg_id, conv_id),
        )
        if cursor.rowcount > 0:
            conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (utc_now(), conv_id))
        return cursor.rowcount > 0


def delete_messages_from(conv_id: int, msg_id: int, inclusive: bool = True) -> list[str]:
    op = ">=" if inclusive else ">"
    with get_db() as conn:
        rows = conn.execute(
            f"SELECT attachment_stored_name FROM chat_messages WHERE conversation_id = ? AND id {op} ? AND attachment_stored_name IS NOT NULL",
            (conv_id, msg_id),
        ).fetchall()
        files = [str(r["attachment_stored_name"]) for r in rows]
        conn.execute(f"DELETE FROM chat_messages WHERE conversation_id = ? AND id {op} ?", (conv_id, msg_id))
        conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (utc_now(), conv_id))
        return files


def delete_conversation(conv_id: int) -> tuple[bool, list[str]]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT attachment_stored_name FROM chat_messages WHERE conversation_id = ? AND attachment_stored_name IS NOT NULL",
            (conv_id,),
        ).fetchall()
        files = [str(r["attachment_stored_name"]) for r in rows]
        cursor = conn.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
        return cursor.rowcount > 0, files
