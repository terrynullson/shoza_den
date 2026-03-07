# -*- coding: utf-8 -*-
"""
Доступ к SQLite. Минимальный слой без тяжёлой миграционной системы.
"""
from datetime import date
from pathlib import Path
from typing import List, Optional, Sequence

import aiosqlite

from .schema import init_db

APPROVAL_APPROVED = "approved_manual"
APPROVAL_TIMEOUT = "timeout"
APPROVAL_MANUAL_FULL = "manual_full"
APPROVAL_REJECTED = "rejected"
APPROVAL_AUTO = "approved_auto"
APPROVAL_MANUAL_CHANNEL = "manual_channel_confirmed"

OBS_STATUS_NEW = "new"
OBS_STATUS_ASKED = "asked"
OBS_STATUS_CONFIRMED = "confirmed"
OBS_STATUS_IGNORED = "ignored"


async def get_connection(db_path: str):
    conn = await aiosqlite.connect(db_path)
    # Мягкая защита от "database is locked" при коротких конкурентных операциях.
    await conn.execute("PRAGMA busy_timeout = 5000")
    return conn


_MIGRATION_POSTS_MULTIPLE = "posts_allow_multiple_per_date"


async def _migrate_posts_allow_multiple_per_date(db_path: str) -> None:
    """
    Один раз убирает UNIQUE(post_date): пересоздаёт таблицу posts без ограничения,
    копирует данные. После миграции за один день может быть несколько записей.
    """
    conn = await get_connection(db_path)
    try:
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations (version TEXT PRIMARY KEY)"
        )
        cur = await conn.execute(
            "SELECT 1 FROM schema_migrations WHERE version = ?",
            (_MIGRATION_POSTS_MULTIPLE,),
        )
        if await cur.fetchone():
            return
        await conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS posts_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                post_date DATE NOT NULL,
                day_of_week TEXT NOT NULL,
                message_text TEXT NOT NULL,
                approval_status TEXT NOT NULL,
                ai_provider TEXT NOT NULL DEFAULT 'simple',
                draft_source TEXT NOT NULL DEFAULT 'auto',
                channel_message_id INTEGER,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                sent_at TEXT
            );
            INSERT INTO posts_new SELECT id, post_date, day_of_week, message_text, approval_status,
                ai_provider, draft_source, channel_message_id, created_at, sent_at FROM posts;
            DROP TABLE posts;
            ALTER TABLE posts_new RENAME TO posts;
            CREATE INDEX IF NOT EXISTS idx_posts_post_date ON posts(post_date);
            CREATE INDEX IF NOT EXISTS idx_posts_approval_status ON posts(approval_status);
            """
        )
        await conn.execute(
            "INSERT OR IGNORE INTO schema_migrations(version) VALUES(?)",
            (_MIGRATION_POSTS_MULTIPLE,),
        )
        await conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_posts_channel_message_id
                ON posts(channel_message_id) WHERE channel_message_id IS NOT NULL
            """
        )
        await conn.commit()
    finally:
        await conn.close()


async def ensure_db(db_path: str) -> None:
    schema_path = (Path(__file__).parent / "schema.sql").resolve()
    init_db(db_path, schema_path)
    await _migrate_columns(db_path)


async def _migrate_columns(db_path: str) -> None:
    """
    Минимальная миграция для существующих БД:
    добавляем только недостающие колонки/индексы/таблицы.
    """
    await _migrate_posts_allow_multiple_per_date(db_path)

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
        await _add_column_if_missing(
            conn,
            columns,
            "channel_message_id",
            "ALTER TABLE posts ADD COLUMN channel_message_id INTEGER",
        )

        await conn.executescript(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_posts_channel_message_id
                ON posts(channel_message_id)
                WHERE channel_message_id IS NOT NULL;

            CREATE TABLE IF NOT EXISTS channel_observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                channel_chat_id TEXT NOT NULL,
                channel_username TEXT,
                message_id INTEGER NOT NULL,
                message_date_utc TEXT NOT NULL,
                observed_date_local DATE NOT NULL,
                weekday_local TEXT NOT NULL,
                message_text TEXT NOT NULL,
                review_status TEXT NOT NULL DEFAULT 'new',
                asked_at TEXT,
                reviewed_at TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(channel_chat_id, message_id)
            );

            CREATE INDEX IF NOT EXISTS idx_channel_observations_date_status
                ON channel_observations(observed_date_local, review_status);
            """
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
    channel_message_id: Optional[int] = None,
) -> int:
    conn = await get_connection(db_path)
    try:
        await conn.execute(
            """
            INSERT INTO posts (
                post_date, day_of_week, message_text, approval_status,
                ai_provider, draft_source, sent_at, channel_message_id
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                post_date.isoformat(),
                day_of_week,
                message_text,
                approval_status,
                ai_provider,
                draft_source,
                sent_at,
                channel_message_id,
            ),
        )
        await conn.commit()
        cur = await conn.execute("SELECT last_insert_rowid()")
        row = await cur.fetchone()
        return row[0] if row else 0
    finally:
        await conn.close()


async def has_post_for_date(db_path: str, post_date: date) -> bool:
    """Есть ли хотя бы один пост за указанную дату (для safe-mode и проверок)."""
    conn = await get_connection(db_path)
    try:
        cur = await conn.execute(
            "SELECT 1 FROM posts WHERE post_date = ? LIMIT 1",
            (post_date.isoformat(),),
        )
        return await cur.fetchone() is not None
    finally:
        await conn.close()


async def get_post_by_date(db_path: str, post_date: date) -> Optional[dict]:
    """Возвращает одну запись за дату (последнюю по id), если есть. Для совместимости."""
    conn = await get_connection(db_path)
    try:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute(
            """
            SELECT id, post_date, day_of_week, message_text, approval_status,
                   ai_provider, draft_source, channel_message_id, created_at, sent_at
            FROM posts WHERE post_date = ? ORDER BY id DESC LIMIT 1
            """,
            (post_date.isoformat(),),
        )
        row = await cur.fetchone()
        return dict(row) if row else None
    finally:
        await conn.close()


async def get_post_counts_by_date(db_path: str, post_date: date) -> tuple[int, int]:
    """
    Возвращает (aut_count, manual_count) за дату:
    - aut: посты, опубликованные ботом (любой источник кроме manual_channel_confirmed);
    - manual: посты с approval_status = manual_channel_confirmed (ручной пост в канале, подтверждён ботом).
    """
    conn = await get_connection(db_path)
    try:
        cur = await conn.execute(
            """
            SELECT
                SUM(CASE WHEN approval_status = ? THEN 1 ELSE 0 END),
                SUM(CASE WHEN approval_status != ? THEN 1 ELSE 0 END)
            FROM posts WHERE post_date = ?
            """,
            (APPROVAL_MANUAL_CHANNEL, APPROVAL_MANUAL_CHANNEL, post_date.isoformat()),
        )
        row = await cur.fetchone()
        if not row or (row[0] is None and row[1] is None):
            return 0, 0
        manual = int(row[0] or 0)
        aut = int(row[1] or 0)
        return aut, manual
    finally:
        await conn.close()


async def get_post_by_channel_message_id(db_path: str, channel_message_id: int) -> Optional[dict]:
    conn = await get_connection(db_path)
    try:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute(
            """
            SELECT id, post_date, day_of_week, message_text, approval_status,
                   ai_provider, draft_source, channel_message_id, created_at, sent_at
            FROM posts
            WHERE channel_message_id = ?
            """,
            (channel_message_id,),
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
                          ai_provider, draft_source, channel_message_id, created_at, sent_at
                   FROM posts WHERE approval_status = ? ORDER BY post_date DESC LIMIT ?""",
                (approval_status, limit),
            )
        else:
            cur = await conn.execute(
                """SELECT id, post_date, day_of_week, message_text, approval_status,
                          ai_provider, draft_source, channel_message_id, created_at, sent_at
                   FROM posts ORDER BY post_date DESC LIMIT ?""",
                (limit,),
            )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]
    finally:
        await conn.close()


async def upsert_channel_observation(
    db_path: str,
    channel_chat_id: str,
    channel_username: Optional[str],
    message_id: int,
    message_date_utc: str,
    observed_date_local: date,
    weekday_local: str,
    message_text: str,
) -> int:
    conn = await get_connection(db_path)
    try:
        await conn.execute(
            """
            INSERT INTO channel_observations (
                channel_chat_id, channel_username, message_id, message_date_utc,
                observed_date_local, weekday_local, message_text, review_status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(channel_chat_id, message_id) DO UPDATE SET
                channel_username = excluded.channel_username,
                message_date_utc = excluded.message_date_utc,
                observed_date_local = excluded.observed_date_local,
                weekday_local = excluded.weekday_local,
                message_text = excluded.message_text
            """,
            (
                channel_chat_id,
                channel_username,
                message_id,
                message_date_utc,
                observed_date_local.isoformat(),
                weekday_local,
                message_text,
                OBS_STATUS_NEW,
            ),
        )
        await conn.commit()

        conn.row_factory = aiosqlite.Row
        cur = await conn.execute(
            """
            SELECT id
            FROM channel_observations
            WHERE channel_chat_id = ? AND message_id = ?
            """,
            (channel_chat_id, message_id),
        )
        row = await cur.fetchone()
        return int(row[0]) if row else 0
    finally:
        await conn.close()


async def get_channel_observation_by_id(db_path: str, observation_id: int) -> Optional[dict]:
    conn = await get_connection(db_path)
    try:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute(
            """
            SELECT id, channel_chat_id, channel_username, message_id, message_date_utc,
                   observed_date_local, weekday_local, message_text, review_status,
                   asked_at, reviewed_at, created_at
            FROM channel_observations
            WHERE id = ?
            """,
            (observation_id,),
        )
        row = await cur.fetchone()
        return dict(row) if row else None
    finally:
        await conn.close()


async def get_latest_channel_candidate_for_date(
    db_path: str,
    post_date: date,
    statuses: Sequence[str],
    channel_chat_id: Optional[str] = None,
) -> Optional[dict]:
    if not statuses:
        return None

    conn = await get_connection(db_path)
    try:
        conn.row_factory = aiosqlite.Row
        placeholders = ",".join("?" for _ in statuses)
        params: list = [post_date.isoformat(), *statuses]

        chat_filter = ""
        if channel_chat_id:
            chat_filter = " AND o.channel_chat_id = ?"
            params.append(channel_chat_id)

        cur = await conn.execute(
            f"""
            SELECT o.id, o.channel_chat_id, o.channel_username, o.message_id, o.message_date_utc,
                   o.observed_date_local, o.weekday_local, o.message_text, o.review_status,
                   o.asked_at, o.reviewed_at, o.created_at
            FROM channel_observations AS o
            LEFT JOIN posts AS p ON p.channel_message_id = o.message_id
            WHERE o.observed_date_local = ?
              AND o.review_status IN ({placeholders})
              AND p.id IS NULL
              {chat_filter}
            ORDER BY o.message_date_utc DESC, o.id DESC
            LIMIT 1
            """,
            tuple(params),
        )
        row = await cur.fetchone()
        return dict(row) if row else None
    finally:
        await conn.close()


async def mark_channel_observation_asked(db_path: str, observation_id: int, asked_at: str) -> None:
    conn = await get_connection(db_path)
    try:
        await conn.execute(
            """
            UPDATE channel_observations
            SET review_status = ?, asked_at = ?
            WHERE id = ?
            """,
            (OBS_STATUS_ASKED, asked_at, observation_id),
        )
        await conn.commit()
    finally:
        await conn.close()


async def mark_channel_observation_reviewed(
    db_path: str,
    observation_id: int,
    status: str,
    reviewed_at: str,
) -> None:
    conn = await get_connection(db_path)
    try:
        await conn.execute(
            """
            UPDATE channel_observations
            SET review_status = ?, reviewed_at = ?
            WHERE id = ?
            """,
            (status, reviewed_at, observation_id),
        )
        await conn.commit()
    finally:
        await conn.close()


async def stats_by_approval(db_path: str) -> dict:
    """Количество постов по каждому статусу для аналитики."""
    conn = await get_connection(db_path)
    try:
        cur = await conn.execute(
            "SELECT approval_status, COUNT(*) AS cnt FROM posts GROUP BY approval_status"
        )
        rows = await cur.fetchall()
        return {row[0]: row[1] for row in rows}
    finally:
        await conn.close()
