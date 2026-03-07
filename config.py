# -*- coding: utf-8 -*-
"""
Настройки из .env.
"""
import os
from pathlib import Path
from zoneinfo import ZoneInfo


def _env(key: str, default: str = "") -> str:
    return os.environ.get(key, default).strip()


# Telegram
BOT_TOKEN = _env("SHOZA_BOT_TOKEN")
CHANNEL_ID = _env("SHOZA_CHANNEL_ID")  # @shoza_den или -1001234567890
# Один админ (совместимость): SHOZA_ADMIN_CHAT_ID=123
# Несколько: SHOZA_ADMIN_CHAT_IDS=123,456,789
# Кто получает утренний auto-review: SHOZA_REVIEW_ADMIN_CHAT_ID=123
ADMIN_CHAT_ID = _env("SHOZA_ADMIN_CHAT_ID")
ADMIN_CHAT_IDS_RAW = _env("SHOZA_ADMIN_CHAT_IDS")
REVIEW_ADMIN_CHAT_ID = _env("SHOZA_REVIEW_ADMIN_CHAT_ID")


def admin_chat_ids() -> set:
    """Множество chat_id админов. Если задан ADMIN_CHAT_IDS — парсим; иначе один ADMIN_CHAT_ID."""
    if ADMIN_CHAT_IDS_RAW:
        return {int(x.strip()) for x in ADMIN_CHAT_IDS_RAW.split(",") if x.strip()}
    if ADMIN_CHAT_ID:
        try:
            return {int(ADMIN_CHAT_ID)}
        except ValueError:
            pass
    return set()


def review_admin_chat_id():
    """Chat_id того, кто получает auto-review. Если не задан — первый из списка админов."""
    if REVIEW_ADMIN_CHAT_ID:
        try:
            return int(REVIEW_ADMIN_CHAT_ID)
        except ValueError:
            pass
    ids = admin_chat_ids()
    return min(ids) if ids else None

# AI: simple | yandex | deepseek | local
AI_PROVIDER = _env("SHOZA_AI_PROVIDER", "deepseek")
AI_TIMEOUT_SECONDS = float(_env("SHOZA_AI_TIMEOUT_SECONDS", "25"))

# Провайдеры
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

# Единая timezone для всех расчётов даты/времени
TIMEZONE = _env("SHOZA_TIMEZONE", "Europe/Moscow")
TIMEZONE_NAME = TIMEZONE  # для вывода в /time, /status
BOT_TIMEZONE = ZoneInfo(TIMEZONE)

# Расписание (по BOT_TIMEZONE)
POST_HOUR = int(_env("SHOZA_POST_HOUR", "7"))
POST_MINUTE = int(_env("SHOZA_POST_MINUTE", "0"))
REVIEW_TIMEOUT_MINUTES = int(_env("SHOZA_REVIEW_TIMEOUT_MINUTES", "45"))

# Проверка канала
CHANNEL_CHECK_INTERVAL_MINUTES = int(_env("SHOZA_CHANNEL_CHECK_INTERVAL_MINUTES", "60"))
CHANNEL_CHECK_FIRST_DELAY_SECONDS = int(_env("SHOZA_CHANNEL_CHECK_FIRST_DELAY_SECONDS", "120"))
