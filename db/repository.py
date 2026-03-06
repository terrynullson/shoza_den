# -*- coding: utf-8 -*-
"""
Доступ к истории постов. Один слой — всё в одном файле для простоты.
"""
import aiosqlite
from datetime import date
from pathlib import Path
from typing import List, Optional

from .schema import init_db

APPROVAL_APPROVED = "approved_manual"
APPROVAL_TIMEOUT = "timeout"
APPROVAL_MANUAL_FULL = "manual_full"
APPROVAL_REJECTED = "rejected"
APPROVAL_AUTO = "approved_auto"


async def get_connection(db_path: str):
    conn = await aiosqlite.connect(db_path)
    # Мягкая защита от "database is locked" при коротких конкурентных операциях.
    await conn.execute("PRAGMA busy_timeout = 5000")
    return conn


async def ensure_db(db_path: str) -> None:
    schema_path = Path(__file__).parent / "schema.sql"
    schema_path = schema_path.resolve()
    init_db(db_path, schema_path)
    await _migrate_columns(db_path)


async def _migrate_columns(db_path: str) -> None:
    """
    Минимальная миграция для существующих БД:
    добавляем диагностические поля, если их ещё нет.
    """
    conn = await get_connection(db_path)
    try:
        cur = await conn.execute("PRAGMA table_info(posts)")
        rows = await cur.fetchall()
        columns = {row[1] for row in rows}

        await _add_column_if_missing(
            conn,
            columns,
            "ai_provider",
            "ALTER TABLE posts ADD COLUMN ai_provider TEXT NOT NULL DEFAULT 'simple'",
        )
        await _add_column_if_missing(
            conn,
            columns,
            "draft_source",
            "ALTER TABLE posts ADD COLUMN draft_source TEXT NOT NULL DEFAULT 'auto'",
        )
        await conn.commit()
    finally:
        await conn.close()


async def _add_column_if_missing(conn: aiosqlite.Connection, columns: set[str], name: str, ddl: str) -> None:
    if name in columns:
        return
    try:
        await conn.execute(ddl)
        columns.add(name)
    except Exception as exc:
        # Без тяжёлой системы миграций: игнорируем только состояние "колонка уже есть"
        # (например, если параллельно мигрировал другой процесс).
        if "duplicate column name" not in str(exc).lower():
            raise


async def insert_post(
    db_path: str,
    post_date: date,
    day_of_week: str,
    message_text: str,
    approval_status: str,
    ai_provider: str = "simple",
    draft_source: str = "auto",
    sent_at: Optional[str] = None,
) -> int:
    conn = await get_connection(db_path)
    try:
        await conn.execute(
            """
            INSERT INTO posts (
                post_date, day_of_week, message_text, approval_status, ai_provider, draft_source, sent_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                post_date.isoformat(),
                day_of_week,
                message_text,
                approval_status,
                ai_provider,
                draft_source,
                sent_at,
            ),
        )
        await conn.commit()
        cur = await conn.execute("SELECT last_insert_rowid()")
        row = await cur.fetchone()
        return row[0] if row else 0
    finally:
        await conn.close()


async def get_post_by_date(db_path: str, post_date: date) -> Optional[dict]:
    conn = await get_connection(db_path)
    try:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute(
            """
            SELECT id, post_date, day_of_week, message_text, approval_status,
                   ai_provider, draft_source, created_at, sent_at
            FROM posts WHERE post_date = ?
            """,
            (post_date.isoformat(),),
        )
        row = await cur.fetchone()
        return dict(row) if row else None
    finally:
        await conn.close()


async def list_posts(
    db_path: str,
    limit: int = 100,
    approval_status: Optional[str] = None,
) -> List[dict]:
    conn = await get_connection(db_path)
    try:
        conn.row_factory = aiosqlite.Row
        if approval_status:
            cur = await conn.execute(
                """SELECT id, post_date, day_of_week, message_text, approval_status,
                          ai_provider, draft_source, created_at, sent_at
                   FROM posts WHERE approval_status = ? ORDER BY post_date DESC LIMIT ?""",
                (approval_status, limit),
            )
        else:
            cur = await conn.execute(
                """SELECT id, post_date, day_of_week, message_text, approval_status,
                          ai_provider, draft_source, created_at, sent_at
                   FROM posts ORDER BY post_date DESC LIMIT ?""",
                (limit,),
            )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]
    finally:
        await conn.close()


async def stats_by_approval(db_path: str) -> dict:
    """Количество постов по каждому статусу — для аналитики."""
    conn = await get_connection(db_path)
    try:
        cur = await conn.execute(
            "SELECT approval_status, COUNT(*) AS cnt FROM posts GROUP BY approval_status"
        )
        rows = await cur.fetchall()
        return {row[0]: row[1] for row in rows}
    finally:
        await conn.close()
