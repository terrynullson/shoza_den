-- История постов канала «День, если что»
-- Статусы одобрения: различаем ручное одобрение, тайм-аут и полностью ручной пост

-- Одна публикация = одна запись; за один день может быть несколько постов (авт., руч., force).
CREATE TABLE IF NOT EXISTS posts (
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

-- approval_status:
--   approved_manual           — выбран и подтверждён вариант
--   timeout                   — опубликовано по тайм-ауту
--   manual_full               — полностью ручной текст
--   rejected                  — отклонено
--   approved_auto             — автопост без ручного подтверждения
--   manual_channel_confirmed  — подтверждённый ручной пост из канала

CREATE INDEX IF NOT EXISTS idx_posts_post_date ON posts(post_date);
CREATE INDEX IF NOT EXISTS idx_posts_approval_status ON posts(approval_status);
-- idx_posts_channel_message_id создаётся в repository._migrate_columns() после добавления колонки
-- (на старых БД колонки ещё нет при первом выполнении schema.sql)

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
