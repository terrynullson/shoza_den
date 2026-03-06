# -*- coding: utf-8 -*-
"""
Настройки из .env. Один источник — смена провайдера в одну переменную.
"""
import os
from pathlib import Path

def _env(key: str, default: str = "") -> str:
    return os.environ.get(key, default).strip()


# Telegram
BOT_TOKEN = _env("SHOZA_BOT_TOKEN")
CHANNEL_ID = _env("SHOZA_CHANNEL_ID")  # @shoza_den или -1001234567890
ADMIN_CHAT_ID = _env("SHOZA_ADMIN_CHAT_ID")  # твой chat_id для admin workflow

# AI: какой провайдер использовать (simple | yandex | deepseek | local)
AI_PROVIDER = _env("SHOZA_AI_PROVIDER", "deepseek")
AI_TIMEOUT_SECONDS = float(_env("SHOZA_AI_TIMEOUT_SECONDS", "25"))

# Провайдеры — свои ключи (для этапа 2)
YANDEX_API_KEY = _env("SHOZA_YANDEX_API_KEY")
YANDEX_FOLDER_ID = _env("SHOZA_YANDEX_FOLDER_ID")
DEEPSEEK_API_KEY = _env("SHOZA_DEEPSEEK_API_KEY")
DEEPSEEK_MODEL = _env("SHOZA_DEEPSEEK_MODEL", "deepseek-chat")
DEEPSEEK_BASE_URL = _env("SHOZA_DEEPSEEK_BASE_URL", "https://api.deepseek.com")
LOCAL_AI_BASE_URL = _env("SHOZA_LOCAL_AI_BASE_URL", "http://localhost:11434")
LOCAL_AI_MODEL = _env("SHOZA_LOCAL_AI_MODEL", "")

# БД (SQLite по умолчанию)
DATA_DIR = Path(_env("SHOZA_DATA_DIR", str(Path(__file__).parent / "data")))
DB_PATH = str(DATA_DIR / "posts.db")

# Расписание: локальное время сервера/хоста, где запущен бот.
# Отдельная timezone-инфраструктура в проекте не используется намеренно.
POST_HOUR = int(_env("SHOZA_POST_HOUR", "7"))
POST_MINUTE = int(_env("SHOZA_POST_MINUTE", "0"))
REVIEW_TIMEOUT_MINUTES = int(_env("SHOZA_REVIEW_TIMEOUT_MINUTES", "45"))
