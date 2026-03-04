import logging
import os
import random
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s | %(levelname)s | %(message)s",
)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
CHANNEL_ID = os.getenv("TELEGRAM_CHANNEL_ID")
TIMEZONE = os.getenv("TIMEZONE", "Europe/Moscow")
WINDOW_START_HOUR = int(os.getenv("WINDOW_START_HOUR", "9"))
WINDOW_END_HOUR = int(os.getenv("WINDOW_END_HOUR", "21"))

WEEKDAYS_RU = [
    "понедельник",
    "вторник",
    "среда",
    "четверг",
    "пятница",
    "суббота",
    "воскресенье",
]


def validate_env() -> None:
    if not BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN не задан")
    if not CHANNEL_ID:
        raise RuntimeError("TELEGRAM_CHANNEL_ID не задан")
    if WINDOW_START_HOUR < 0 or WINDOW_START_HOUR > 23:
        raise RuntimeError("WINDOW_START_HOUR должен быть в диапазоне 0-23")
    if WINDOW_END_HOUR < 1 or WINDOW_END_HOUR > 24:
        raise RuntimeError("WINDOW_END_HOUR должен быть в диапазоне 1-24")
    if WINDOW_START_HOUR >= WINDOW_END_HOUR:
        raise RuntimeError("WINDOW_START_HOUR должен быть меньше WINDOW_END_HOUR")


def build_message(now: datetime) -> str:
    """Формируем сообщение. Здесь позже удобно подключить AI-блок с фактами/шутками."""
    weekday = WEEKDAYS_RU[now.weekday()]
    return f"Сегодня {weekday}."


def send_to_telegram(text: str) -> None:
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    response = requests.post(
        url,
        json={
            "chat_id": CHANNEL_ID,
            "text": text,
        },
        timeout=30,
    )
    response.raise_for_status()


def pick_random_time_for_day(day: datetime) -> datetime:
    start = day.replace(hour=WINDOW_START_HOUR, minute=0, second=0, microsecond=0)
    end = day.replace(hour=WINDOW_END_HOUR, minute=0, second=0, microsecond=0)
    random_seconds = random.randint(0, int((end - start).total_seconds()) - 1)
    return start + timedelta(seconds=random_seconds)


def seconds_until(target: datetime, now: datetime) -> int:
    return max(0, int((target - now).total_seconds()))


def main() -> None:
    validate_env()
    tz = ZoneInfo(TIMEZONE)

    logger.info("Сервис запущен. Часовой пояс: %s", TIMEZONE)

    while True:
        now = datetime.now(tz)
        send_day = now
        random_send_time = pick_random_time_for_day(send_day)

        if random_send_time <= now:
            send_day = now + timedelta(days=1)
            random_send_time = pick_random_time_for_day(send_day)

        wait_seconds = seconds_until(random_send_time, now)
        logger.info("Следующая отправка: %s (через %s сек)", random_send_time.isoformat(), wait_seconds)
        time.sleep(wait_seconds)

        send_moment = datetime.now(tz)
        message = build_message(send_moment)

        try:
            send_to_telegram(message)
            logger.info("Сообщение отправлено: %s", message)
        except Exception as exc:
            logger.exception("Ошибка отправки в Telegram: %s", exc)

        # Небольшая пауза, чтобы избежать повтора в ту же секунду
        time.sleep(1)


if __name__ == "__main__":
    main()
