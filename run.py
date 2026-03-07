# -*- coding: utf-8 -*-
"""
Точка входа:
- автопост по расписанию;
- приватный админский workflow с 5 вариантами, доработкой и подтверждением.
"""
import asyncio
import html
import logging
import sys
from secrets import token_hex
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, time, timezone
from typing import List, Optional

from dotenv import load_dotenv
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, Message, Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

load_dotenv()

import config
from ai import get_generator
from db import repository
from text_utils import cb_data, normalize_text, parse_cb_data, to_final_post_formats

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("shoza")


# Дни недели по-русски
WEEKDAYS = [
    "понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"
]

CB_PICK_PREFIX = "pick:"
CB_OWN = "own"
CB_CANCEL = "cancel_flow"
CB_PUBLISH = "publish"
CB_REFINE = "refine"
CB_BACK = "back_to_variants"
CB_REFRESH = "refresh"
CB_OBS_PREFIX = "obs:"
MENU_PREFIX = "menu:"
CB_OBS_CONFIRM = "confirm"
CB_OBS_IGNORE = "ignore"
CB_OBS_PREPARE = "prepare"


@dataclass
class AdminSession:
    session_key: str
    post_date: date
    day_name: str
    variants: List[str] = field(default_factory=list)
    selected_index: Optional[int] = None
    current_text: str = ""
    preview_text: str = ""
    waiting_for: Optional[str] = None  # edit_instruction | manual_text
    draft_source: str = "ai_variant"
    ai_provider: str = "simple"
    source_mode: str = "manual_prepare"  # manual_prepare | daily_auto
    timeout_job_name: Optional[str] = None


SESSIONS: dict[int, AdminSession] = {}
AUTO_CANCELLED_DATES: set[str] = set()
PUBLISH_LOCK = asyncio.Lock()


def today_weekday_ru() -> str:
    return WEEKDAYS[today_msk().weekday()]


def weekday_ru(value: date) -> str:
    return WEEKDAYS[value.weekday()]


def now_msk() -> datetime:
    return datetime.now(config.BOT_TIMEZONE)


def today_msk() -> date:
    return now_msk().date()


def _as_aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _to_utc_iso(value: datetime) -> str:
    return _as_aware_utc(value).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _to_moscow(value: datetime) -> datetime:
    return _as_aware_utc(value).astimezone(config.BOT_TIMEZONE)


def _next_auto_review_at(base_dt: Optional[datetime] = None) -> datetime:
    base = base_dt or now_msk()
    target = base.replace(
        hour=config.POST_HOUR,
        minute=config.POST_MINUTE,
        second=0,
        microsecond=0,
    )
    if base >= target:
        target += timedelta(days=1)
    return target


def _is_target_channel(chat) -> bool:
    if not chat or not config.CHANNEL_ID:
        return False
    target = config.CHANNEL_ID.strip()
    if target.startswith("@"):
        return bool(chat.username) and f"@{chat.username}".lower() == target.lower()
    return str(chat.id) == target


def _extract_channel_text(message: Message) -> str:
    return _normalize_text((message.text or message.caption or "").strip())


def _looks_like_post_candidate(text: str) -> bool:
    if not text:
        return False
    if text.startswith("/"):
        return False
    alnum_len = sum(1 for ch in text if ch.isalnum())
    return alnum_len >= 3


def _observation_cb_data(action: str, observation_id: int) -> str:
    return f"{CB_OBS_PREFIX}{action}:{observation_id}"


def _parse_observation_cb(payload: str) -> tuple[Optional[str], Optional[int]]:
    if not payload.startswith(CB_OBS_PREFIX):
        return None, None
    raw = payload[len(CB_OBS_PREFIX):]
    if ":" not in raw:
        return None, None
    action, obs_id_raw = raw.split(":", 1)
    if not obs_id_raw.isdigit():
        return None, None
    return action, int(obs_id_raw)


def _is_admin_chat(chat_id: Optional[int]) -> bool:
    return bool(chat_id) and int(chat_id) in config.admin_chat_ids()


def _is_review_admin(chat_id: Optional[int]) -> bool:
    rid = config.review_admin_chat_id()
    return bool(chat_id) and rid is not None and int(chat_id) == rid


def _require_admin(update: Update) -> bool:
    chat = update.effective_chat
    return _is_admin_chat(chat.id if chat else None)


def _get_session(chat_id: int) -> Optional[AdminSession]:
    return SESSIONS.get(chat_id)


def _drop_session(chat_id: int) -> None:
    SESSIONS.pop(chat_id, None)


def _normalize_text(text: str) -> str:
    return normalize_text(text)


def _to_final_post_formats(raw_text: str, day_name: str, post_date: Optional[date] = None) -> tuple[str, str]:
    return to_final_post_formats(raw_text, day_name, post_date=post_date)


def _cb_data(session_key: str, action: str) -> str:
    return cb_data(session_key, action)


def _parse_cb_data(payload: str) -> tuple[str, str]:
    return parse_cb_data(payload)


def _variants_keyboard(session_key: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Вариант 1", callback_data=_cb_data(session_key, f"{CB_PICK_PREFIX}0")),
                InlineKeyboardButton("Вариант 2", callback_data=_cb_data(session_key, f"{CB_PICK_PREFIX}1")),
            ],
            [
                InlineKeyboardButton("Вариант 3", callback_data=_cb_data(session_key, f"{CB_PICK_PREFIX}2")),
                InlineKeyboardButton("Вариант 4", callback_data=_cb_data(session_key, f"{CB_PICK_PREFIX}3")),
            ],
            [
                InlineKeyboardButton("Вариант 5", callback_data=_cb_data(session_key, f"{CB_PICK_PREFIX}4")),
            ],
            [
                InlineKeyboardButton("Обновить", callback_data=_cb_data(session_key, CB_REFRESH)),
            ],
            [
                InlineKeyboardButton("Свой вариант", callback_data=_cb_data(session_key, CB_OWN)),
                InlineKeyboardButton("Отмена", callback_data=_cb_data(session_key, CB_CANCEL)),
            ],
        ]
    )


def _preview_keyboard(session_key: str, can_refine_more: bool = False) -> InlineKeyboardMarkup:
    refine_label = "Доработать ещё" if can_refine_more else "Доработать"
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Опубликовать", callback_data=_cb_data(session_key, CB_PUBLISH)),
                InlineKeyboardButton(refine_label, callback_data=_cb_data(session_key, CB_REFINE)),
            ],
            [
                InlineKeyboardButton("Назад к вариантам", callback_data=_cb_data(session_key, CB_BACK)),
                InlineKeyboardButton("Обновить", callback_data=_cb_data(session_key, CB_REFRESH)),
            ],
            [
                InlineKeyboardButton("Отмена", callback_data=_cb_data(session_key, CB_CANCEL)),
            ],
        ]
    )


def _manual_post_keyboard(observation_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "Да, записать",
                    callback_data=_observation_cb_data(CB_OBS_CONFIRM, observation_id),
                ),
                InlineKeyboardButton(
                    "Нет, игнорировать",
                    callback_data=_observation_cb_data(CB_OBS_IGNORE, observation_id),
                ),
            ],
            [
                InlineKeyboardButton(
                    "Подобрать варианты",
                    callback_data=_observation_cb_data(CB_OBS_PREPARE, observation_id),
                ),
            ],
        ]
    )


def _variants_text(variants: List[str]) -> str:
    lines = ["Выбери вариант поста за сегодня:"]
    for idx, item in enumerate(variants[:5], 1):
        lines.append(f"{idx}. {_normalize_text(item)}")
    return "\n".join(lines)


def _observation_message_link(observation: dict) -> str:
    username = (observation.get("channel_username") or "").strip()
    message_id = observation.get("message_id")
    if username and message_id:
        return f"https://t.me/{username}/{message_id}"
    return ""


def _observation_summary(observation: dict) -> str:
    message_date = observation.get("message_date_utc")
    preview = _normalize_text(observation.get("message_text") or "")
    preview = preview if len(preview) <= 220 else f"{preview[:217]}..."
    if message_date:
        try:
            dt_msk = _to_moscow(datetime.fromisoformat(message_date.replace("Z", "+00:00")))
            when = dt_msk.strftime("%H:%M")
        except Exception:
            when = "неизвестно"
    else:
        when = "неизвестно"
    link = _observation_message_link(observation)
    lines = [
        f"Время в канале: {when}",
        f"Текст: {preview or 'без текста'}",
    ]
    if link:
        lines.append(f"Ссылка: {link}")
    return "\n".join(lines)


async def _notify_manual_candidate(
    bot: Bot,
    chat_id: int,
    observation: dict,
    intro: str,
    mark_as_asked: bool = False,
) -> None:
    if mark_as_asked and observation.get("review_status") == repository.OBS_STATUS_NEW:
        await repository.mark_channel_observation_asked(
            config.DB_PATH,
            observation_id=int(observation["id"]),
            asked_at=_to_utc_iso(now_msk()),
        )
        observation["review_status"] = repository.OBS_STATUS_ASKED
    text = (
        f"{intro}\n\n"
        f"{_observation_summary(observation)}\n\n"
        "Считать это постом за сегодня?"
    )
    await bot.send_message(
        chat_id=chat_id,
        text=text,
        reply_markup=_manual_post_keyboard(int(observation["id"])),
    )


async def _latest_unresolved_candidate_for_today() -> Optional[dict]:
    return await repository.get_latest_channel_candidate_for_date(
        config.DB_PATH,
        today_msk(),
        statuses=(repository.OBS_STATUS_NEW, repository.OBS_STATUS_ASKED),
    )


def _timeout_job_name(chat_id: int, post_date: date, session_key: str) -> str:
    return f"review-timeout:{chat_id}:{post_date.isoformat()}:{session_key}"


def _pick_timeout_variant(session: AdminSession) -> tuple[str, int]:
    if not session.variants:
        fallback = session.current_text or f"Сегодня {session.day_name}."
        return fallback, 0
    idx = 2 if len(session.variants) >= 3 else 0
    return session.variants[idx], idx


def _cancel_timeout_job(job_queue, session: AdminSession) -> None:
    if not job_queue or not session.timeout_job_name:
        return
    for job in job_queue.get_jobs_by_name(session.timeout_job_name):
        job.schedule_removal()
    session.timeout_job_name = None


async def _safe_generate_variants(day_name: str, count: int = 5) -> tuple[List[str], str]:
    primary = (config.AI_PROVIDER or "simple").strip().lower()
    providers = [primary]
    if primary != "simple":
        providers.append("simple")

    last_error: Optional[Exception] = None
    for provider in providers:
        try:
            generator = get_generator(provider, config=config)
            variants = await generator.generate_variants(day_name, count=count)
            cleaned = [_normalize_text(v) for v in variants if _normalize_text(v)]
            if cleaned:
                while len(cleaned) < count:
                    cleaned.append(cleaned[-1])
                return cleaned[:count], provider
            raise RuntimeError("empty variants")
        except Exception as exc:
            last_error = exc
            log.exception("AI provider failed: %s", provider)
    raise RuntimeError(f"All providers failed: {last_error}")


async def _safe_refine_text(
    day_name: str,
    base_text: str,
    instruction: str,
    preferred_provider: Optional[str] = None,
) -> tuple[str, str, str]:
    primary = (preferred_provider or config.AI_PROVIDER or "simple").strip().lower()
    providers = [primary]
    if primary != "simple":
        providers.append("simple")
    base = _normalize_text(base_text)
    had_errors = False

    for provider in providers:
        try:
            generator = get_generator(provider, config=config)
            refined = await generator.refine_text(day_name, base_text, instruction)
            result = _normalize_text(refined)
            if result:
                if result == base:
                    return result, provider, "unchanged"
                return result, provider, "updated"
        except Exception:
            had_errors = True
            log.exception("AI refine failed: %s", provider)
    if had_errors:
        return base, "simple", "failed"
    return base, "simple", "unchanged"


async def _send_preview_message(
    bot: Bot,
    chat_id: int,
    session: AdminSession,
    note: str = "",
) -> None:
    plain, html_text = _to_final_post_formats(session.current_text, session.day_name, post_date=session.post_date)
    session.preview_text = plain
    text = f"Предпросмотр:\n\n{html_text}"
    if note:
        text += f"\n\n{html.escape(note)}"
    await bot.send_message(
        chat_id=chat_id,
        text=text,
        parse_mode=ParseMode.HTML,
        reply_markup=_preview_keyboard(
            session.session_key,
            can_refine_more=session.draft_source.endswith("_refined"),
        ),
    )


async def _send_to_channel(bot: Bot, html_text: str) -> Message:
    # Небольшой retry на случай коротких сетевых сбоев.
    last_error: Optional[Exception] = None
    for attempt in range(1, 4):
        try:
            message = await bot.send_message(
                chat_id=config.CHANNEL_ID,
                text=html_text,
                parse_mode=ParseMode.HTML,
            )
            return message
        except Exception as exc:
            last_error = exc
            log.warning("Send to channel failed (attempt %s/3): %s", attempt, exc)
            if attempt < 3:
                await asyncio.sleep(2 * attempt)
    raise RuntimeError(f"Failed to send channel message: {last_error}")


async def _publish_session_text(
    bot: Bot,
    session: AdminSession,
    raw_text: str,
    approval_status: str,
    draft_source: str,
) -> str:
    """
    Возвращает статус:
    - published
    - already_posted
    """
    async with PUBLISH_LOCK:
        existing = await repository.get_post_by_date(config.DB_PATH, session.post_date)
        if existing and session.source_mode != "prepare_force":
            return "already_posted"

        plain_text, html_text = _to_final_post_formats(raw_text, session.day_name, post_date=session.post_date)
        sent_message = await _send_to_channel(bot, html_text)
        sent_at_iso = _to_utc_iso(sent_message.date)
        ch_id = sent_message.message_id

        if existing and session.source_mode == "prepare_force":
            await repository.update_post_by_date(
                config.DB_PATH,
                post_date=session.post_date,
                day_of_week=session.day_name,
                message_text=plain_text,
                approval_status=approval_status,
                ai_provider=session.ai_provider,
                draft_source=draft_source,
                sent_at=sent_at_iso,
                channel_message_id=ch_id,
            )
            return "published"

        await repository.insert_post(
            config.DB_PATH,
            post_date=session.post_date,
            day_of_week=session.day_name,
            message_text=plain_text,
            approval_status=approval_status,
            ai_provider=session.ai_provider,
            draft_source=draft_source,
            sent_at=sent_at_iso,
            channel_message_id=ch_id,
        )
        return "published"


async def _start_review_session(
    bot: Bot,
    chat_id: int,
    post_date: date,
    is_auto: bool,
    job_queue=None,
    force: bool = False,
) -> tuple[bool, str]:
    if not force:
        existing_post = await repository.get_post_by_date(config.DB_PATH, post_date)
        if existing_post:
            return False, "Пост за сегодня уже опубликован."

    existing_session = _get_session(chat_id)
    if existing_session and existing_session.post_date == post_date:
        return False, "Сессия на сегодня уже активна."
    if existing_session:
        _cancel_timeout_job(job_queue, existing_session)
        _drop_session(chat_id)

    day_name = WEEKDAYS[post_date.weekday()]
    variants, provider = await _safe_generate_variants(day_name, count=5)
    if is_auto:
        source_mode = "daily_auto"
    elif force:
        source_mode = "prepare_force"
    else:
        source_mode = "manual_prepare"
    session = AdminSession(
        session_key=token_hex(4),
        post_date=post_date,
        day_name=day_name,
        variants=variants,
        ai_provider=provider,
        source_mode=source_mode,
    )
    SESSIONS[chat_id] = session

    if is_auto:
        timeout_minutes = max(1, int(config.REVIEW_TIMEOUT_MINUTES))
        session.timeout_job_name = _timeout_job_name(chat_id, post_date, session.session_key)
        if job_queue:
            job_queue.run_once(
                _on_review_timeout,
                when=timeout_minutes * 60,
                name=session.timeout_job_name,
                data={"chat_id": chat_id, "session_key": session.session_key, "post_date": post_date.isoformat()},
            )
        intro = "Доброе утро. Вот 5 вариантов на сегодня."
    else:
        intro = "Выбери вариант поста за сегодня:"

    message_text = _variants_text(variants)
    await bot.send_message(
        chat_id=chat_id,
        text=f"{intro}\n\n{message_text}",
        reply_markup=_variants_keyboard(session.session_key),
    )
    return True, "ok"


async def _on_review_timeout(context: ContextTypes.DEFAULT_TYPE) -> None:
    data = context.job.data if context.job else {}
    chat_id = int(data.get("chat_id")) if data and data.get("chat_id") is not None else None
    session_key = data.get("session_key") if data else None
    post_date_raw = data.get("post_date") if data else ""
    if not chat_id or not session_key:
        return

    session = _get_session(chat_id)
    if not session:
        return
    if session.session_key != session_key:
        return
    if session.source_mode != "daily_auto":
        return
    if post_date_raw and post_date_raw in AUTO_CANCELLED_DATES:
        _drop_session(chat_id)
        return

    raw_text, idx = _pick_timeout_variant(session)
    try:
        status = await _publish_session_text(
            context.bot,
            session=session,
            raw_text=raw_text,
            approval_status=repository.APPROVAL_TIMEOUT,
            draft_source="timeout_auto",
        )
    except Exception:
        log.exception("Timeout auto-publish failed")
        await context.bot.send_message(
            chat_id=chat_id,
            text="Таймаут сработал, но автопубликация не удалась. Запусти /prepare вручную.",
        )
        return

    _drop_session(chat_id)
    if status == "published":
        await context.bot.send_message(
            chat_id=chat_id,
            text=f"Ответа не было, опубликовал автоматически вариант {idx + 1}.",
        )
    else:
        await context.bot.send_message(
            chat_id=chat_id,
            text="Таймаут завершён: пост за сегодня уже опубликован, повтор не делал.",
        )


def _status_lines() -> List[str]:
    """Собирает строки для /status (время, дата, пост, сессия, кандидат, следующий review)."""
    now = now_msk()
    today = today_msk()
    lines = [
        f"{now.strftime('%H:%M')}, {now.strftime('%d.%m.%Y')}, {today_weekday_ru()}. {config.TIMEZONE_NAME}.",
    ]
    return lines


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_chat or not update.message:
        return
    if not _require_admin(update):
        await update.message.reply_text("Команда недоступна.")
        return

    today = today_msk()
    existing = await repository.get_post_by_date(config.DB_PATH, today)
    session = _get_session(update.effective_chat.id)
    next_review = _next_auto_review_at()
    lines = list(_status_lines())
    if existing:
        lines.append("Пост за сегодня: опубликован.")
    else:
        lines.append("Пост за сегодня: ещё нет.")
    if session and session.post_date == today:
        lines.append("Активная review-сессия: да.")
    else:
        lines.append("Активная review-сессия: нет.")
    if today.isoformat() in AUTO_CANCELLED_DATES:
        lines.append("Auto-review на сегодня: отменён админом.")
    else:
        lines.append(f"След. auto-review: {next_review.strftime('%H:%M')} ({next_review.strftime('%d.%m')}).")
    candidate = await _latest_unresolved_candidate_for_today()
    if candidate:
        lines.append("Есть неподтверждённое сообщение из канала — ответь на карточку с кнопками или /prepare.")
    if existing:
        await update.message.reply_text("\n".join(lines))
        return
    lines.append(f"Провайдер: {config.AI_PROVIDER}.")
    await update.message.reply_text("\n".join(lines))


async def cmd_prepare(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_chat or not update.message:
        return
    if not _require_admin(update):
        await update.message.reply_text("Команда недоступна.")
        return
    if update.effective_chat.type != "private":
        await update.message.reply_text("Подготовку поста запускай только в личке с ботом.")
        return
    today = today_msk()
    try:
        ok, reason = await _start_review_session(
            context.bot,
            chat_id=update.effective_chat.id,
            post_date=today,
            is_auto=False,
            job_queue=context.job_queue,
        )
    except Exception:
        log.exception("Failed to generate variants")
        await update.message.reply_text("Не удалось подготовить варианты поста. Попробуй позже.")
        return
    if not ok:
        active = _get_session(update.effective_chat.id)
        if active and active.post_date == today:
            await update.message.reply_text(
                f"{reason} Заверши текущую сессию или нажми /cancel.",
                reply_markup=_variants_keyboard(active.session_key),
            )
        else:
            await update.message.reply_text(reason)


async def cmd_prepare_force(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_chat or not update.message:
        return
    if not _require_admin(update):
        await update.message.reply_text("Команда недоступна.")
        return
    if update.effective_chat.type != "private":
        await update.message.reply_text("Подготовку поста запускай только в личке с ботом.")
        return
    today = today_msk()
    try:
        ok, reason = await _start_review_session(
            context.bot,
            chat_id=update.effective_chat.id,
            post_date=today,
            is_auto=False,
            job_queue=context.job_queue,
            force=True,
        )
    except Exception:
        log.exception("Failed to generate variants (prepare_force)")
        await update.message.reply_text("Не удалось подготовить варианты. Попробуй позже.")
        return
    if not ok:
        active = _get_session(update.effective_chat.id)
        if active and active.post_date == today:
            await update.message.reply_text(
                f"{reason} Заверши текущую сессию или нажми /cancel.",
                reply_markup=_variants_keyboard(active.session_key),
            )
        else:
            await update.message.reply_text(reason)
    else:
        await update.message.reply_text("Режим «повторный подбор»: варианты выше. Можно опубликовать ещё один пост за сегодня.")


async def _handle_observation_callback(
    bot: Bot,
    chat_id: int,
    query,
    action: str,
    observation_id: int,
    job_queue=None,
) -> None:
    """Обработка кнопок по ручному посту из канала: confirm, ignore, prepare."""
    obs = await repository.get_channel_observation_by_id(config.DB_PATH, observation_id)
    if not obs:
        await bot.send_message(chat_id=chat_id, text="Наблюдение не найдено.")
        return
    if obs["review_status"] == repository.OBS_STATUS_CONFIRMED:
        await bot.send_message(chat_id=chat_id, text="Это сообщение уже записано как пост за день.")
        return
    if obs["review_status"] == repository.OBS_STATUS_IGNORED:
        await bot.send_message(chat_id=chat_id, text="Это сообщение уже проигнорировано.")
        return

    post_date = date.fromisoformat(obs["observed_date_local"])
    if action == CB_OBS_CONFIRM:
        existing = await repository.get_post_by_date(config.DB_PATH, post_date)
        if existing:
            await repository.mark_channel_observation_reviewed(
                config.DB_PATH,
                observation_id=observation_id,
                status=repository.OBS_STATUS_IGNORED,
                reviewed_at=_to_utc_iso(now_msk()),
            )
            await bot.send_message(chat_id=chat_id, text="Пост за этот день уже есть в базе. Кандидат помечен как игнор.")
            return
        await repository.insert_post(
            config.DB_PATH,
            post_date=post_date,
            day_of_week=obs["weekday_local"],
            message_text=_normalize_text(obs["message_text"] or ""),
            approval_status=repository.APPROVAL_MANUAL_CHANNEL,
            ai_provider="manual",
            draft_source="manual_channel_post",
            sent_at=obs["message_date_utc"] or _to_utc_iso(now_msk()),
            channel_message_id=obs["message_id"],
        )
        await repository.mark_channel_observation_reviewed(
            config.DB_PATH,
            observation_id=observation_id,
            status=repository.OBS_STATUS_CONFIRMED,
            reviewed_at=_to_utc_iso(now_msk()),
        )
        await bot.send_message(chat_id=chat_id, text="Записал как пост за сегодня. Автопубликация на этот день не пойдёт.")
        return

    if action == CB_OBS_IGNORE:
        await repository.mark_channel_observation_reviewed(
            config.DB_PATH,
            observation_id=observation_id,
            status=repository.OBS_STATUS_IGNORED,
            reviewed_at=_to_utc_iso(now_msk()),
        )
        await bot.send_message(chat_id=chat_id, text="Игнорирую. По этому сообщению больше не спрошу.")
        return

    if action == CB_OBS_PREPARE:
        await repository.mark_channel_observation_reviewed(
            config.DB_PATH,
            observation_id=observation_id,
            status=repository.OBS_STATUS_IGNORED,
            reviewed_at=_to_utc_iso(now_msk()),
        )
        ok, reason = await _start_review_session(
            bot,
            chat_id=chat_id,
            post_date=post_date,
            is_auto=False,
            job_queue=job_queue,
        )
        if not ok:
            await bot.send_message(chat_id=chat_id, text=reason)
        return

    await bot.send_message(chat_id=chat_id, text="Неизвестное действие.")


def _help_text(admin: bool) -> str:
    if not admin:
        return "Это бот для админов канала. Команды недоступны."
    return (
        "Команды (admin):\n"
        "/time — время и следующий auto-review\n"
        "/status — дата, пост за день, сессия, кандидат из канала\n"
        "/prepare — подобрать 5 вариантов поста на сегодня\n"
        "/prepare_force — подобрать варианты даже если пост уже был\n"
        "/cancel — отменить активную сессию\n"
        "/help — этот список"
    )


def _help_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Статус", callback_data=f"{MENU_PREFIX}status"),
                InlineKeyboardButton("Время", callback_data=f"{MENU_PREFIX}time"),
            ],
            [
                InlineKeyboardButton("Подобрать варианты", callback_data=f"{MENU_PREFIX}prepare"),
                InlineKeyboardButton("Помощь", callback_data=f"{MENU_PREFIX}help"),
            ],
            [InlineKeyboardButton("Отмена", callback_data=f"{MENU_PREFIX}cancel")],
        ]
    )


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_chat or not update.message:
        return
    admin = _is_admin_chat(update.effective_chat.id)
    if not admin:
        await update.message.reply_text(
            "Привет. Я бот для ежедневного поста в канал. "
            "Команды доступны только администраторам."
        )
        return
    text = (
        "Привет. Я бот для ежедневного поста в канал.\n\n"
        "Умею: подбирать варианты поста, дорабатывать текст, публиковать. "
        "По утрам присылаю варианты на выбор; по таймауту могу опубликовать сам. "
        "Слежу за ручными постами в канале и спрашиваю, записать ли их.\n\n"
    ) + _help_text(admin=True)
    await update.message.reply_text(text, reply_markup=_help_keyboard())


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_chat or not update.message:
        return
    admin = _is_admin_chat(update.effective_chat.id)
    text = _help_text(admin)
    if admin:
        await update.message.reply_text(text, reply_markup=_help_keyboard())
    else:
        await update.message.reply_text(text)


async def cmd_time(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_chat or not update.message:
        return
    if not _require_admin(update):
        await update.message.reply_text("Команда недоступна.")
        return
    now = now_msk()
    today = today_msk()
    next_review = _next_auto_review_at()
    text = (
        f"Сейчас у меня {now.strftime('%H:%M')}, {now.strftime('%d.%m.%Y')}, {today_weekday_ru()}. "
        f"Таймзона: {config.TIMEZONE_NAME}. "
        f"Следующий auto-review: {next_review.strftime('%H:%M')} ({next_review.strftime('%d.%m')}). "
        f"Таймаут сессии: {config.REVIEW_TIMEOUT_MINUTES} мин."
    )
    await update.message.reply_text(text)


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_chat or not update.message:
        return
    if not _require_admin(update):
        await update.message.reply_text("Команда недоступна.")
        return
    session = _get_session(update.effective_chat.id)
    had_session = session is not None
    if session:
        _cancel_timeout_job(context.job_queue, session)
        if session.source_mode == "daily_auto":
            AUTO_CANCELLED_DATES.add(session.post_date.isoformat())
    _drop_session(update.effective_chat.id)
    if had_session:
        await update.message.reply_text("Сценарий отменён.")
    else:
        await update.message.reply_text("Активного сценария нет.")


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    chat = update.effective_chat
    if not query or not chat:
        return

    if not _is_admin_chat(chat.id):
        await query.answer("Недоступно.", show_alert=True)
        return

    payload = query.data or ""
    if payload.startswith(MENU_PREFIX):
        await query.answer()
        action = payload[len(MENU_PREFIX):].strip()
        if action == "status":
            today = today_msk()
            existing = await repository.get_post_by_date(config.DB_PATH, today)
            session = _get_session(chat.id)
            next_review = _next_auto_review_at()
            lines = list(_status_lines())
            if existing:
                lines.append("Пост за сегодня: опубликован.")
            else:
                lines.append("Пост за сегодня: ещё нет.")
            if session and session.post_date == today:
                lines.append("Активная review-сессия: да.")
            else:
                lines.append("Активная review-сессия: нет.")
            if today.isoformat() in AUTO_CANCELLED_DATES:
                lines.append("Auto-review на сегодня: отменён админом.")
            else:
                lines.append(f"След. auto-review: {next_review.strftime('%H:%M')} ({next_review.strftime('%d.%m')}).")
            candidate = await _latest_unresolved_candidate_for_today()
            if candidate:
                lines.append("Есть неподтверждённое сообщение из канала.")
            if not existing:
                lines.append(f"Провайдер: {config.AI_PROVIDER}.")
            await context.bot.send_message(chat_id=chat.id, text="\n".join(lines))
        elif action == "time":
            now = now_msk()
            next_review = _next_auto_review_at()
            text = (
                f"Сейчас {now.strftime('%H:%M')}, {now.strftime('%d.%m.%Y')}, {today_weekday_ru()}. "
                f"{config.TIMEZONE_NAME}. След. auto-review: {next_review.strftime('%H:%M')}."
            )
            await context.bot.send_message(chat_id=chat.id, text=text)
        elif action == "prepare":
            session = _get_session(chat.id)
            if session and session.post_date == today_msk():
                await context.bot.send_message(
                    chat_id=chat.id,
                    text="Уже есть активная сессия. Используй кнопки под сообщением или /cancel.",
                    reply_markup=_variants_keyboard(session.session_key),
                )
            else:
                ok, reason = await _start_review_session(
                    context.bot, chat.id, today_msk(), is_auto=False, job_queue=context.job_queue
                )
                if not ok:
                    await context.bot.send_message(chat_id=chat.id, text=reason)
        elif action == "help":
            await context.bot.send_message(
                chat_id=chat.id, text=_help_text(admin=True), reply_markup=_help_keyboard()
            )
        elif action == "cancel":
            session = _get_session(chat.id)
            if session:
                _cancel_timeout_job(context.job_queue, session)
                if session.source_mode == "daily_auto":
                    AUTO_CANCELLED_DATES.add(session.post_date.isoformat())
                _drop_session(chat.id)
                await context.bot.send_message(chat_id=chat.id, text="Сценарий отменён.")
            else:
                await context.bot.send_message(chat_id=chat.id, text="Активного сценария нет.")
        return

    action, obs_id = _parse_observation_cb(payload)
    if action is not None and obs_id is not None:
        await query.answer()
        await _handle_observation_callback(
            context.bot, chat.id, query, action, obs_id, job_queue=context.job_queue
        )
        return

    session = _get_session(chat.id)
    if not session:
        existing_today = await repository.get_post_by_date(config.DB_PATH, today_msk())
        if existing_today:
            await query.answer("Сценарий уже завершён: пост за сегодня опубликован.", show_alert=True)
        else:
            await query.answer("Сценарий неактивен. Запусти /prepare снова.", show_alert=True)
        return

    cb_session_key, data = _parse_cb_data(payload)
    if cb_session_key != session.session_key:
        await query.answer("Эта кнопка устарела. Используй актуальное сообщение.", show_alert=True)
        return
    await query.answer()

    if data == CB_REFRESH:
        _cancel_timeout_job(context.job_queue, session)
        try:
            variants, provider = await _safe_generate_variants(session.day_name, count=5)
        except Exception:
            log.exception("Refresh variants failed")
            await context.bot.send_message(chat_id=chat.id, text="Не удалось обновить варианты. Попробуй ещё раз.")
            return
        session.variants = variants
        session.ai_provider = provider
        session.session_key = token_hex(4)
        session.selected_index = None
        session.current_text = ""
        session.preview_text = ""
        session.waiting_for = None
        session.draft_source = "ai_variant"
        if session.source_mode == "daily_auto" and context.job_queue:
            timeout_minutes = max(1, int(config.REVIEW_TIMEOUT_MINUTES))
            session.timeout_job_name = _timeout_job_name(chat.id, session.post_date, session.session_key)
            context.job_queue.run_once(
                _on_review_timeout,
                when=timeout_minutes * 60,
                name=session.timeout_job_name,
                data={
                    "chat_id": chat.id,
                    "session_key": session.session_key,
                    "post_date": session.post_date.isoformat(),
                },
            )
        await context.bot.send_message(
            chat_id=chat.id,
            text="Новая пятёрка вариантов:\n\n" + _variants_text(variants),
            reply_markup=_variants_keyboard(session.session_key),
        )
        return

    if data.startswith(CB_PICK_PREFIX):
        idx_raw = data.replace(CB_PICK_PREFIX, "", 1)
        if not idx_raw.isdigit():
            return
        idx = int(idx_raw)
        if idx < 0 or idx >= len(session.variants):
            return
        session.selected_index = idx
        session.current_text = session.variants[idx]
        session.preview_text = ""
        session.waiting_for = None
        session.draft_source = "ai_variant"
        await _send_preview_message(
            context.bot,
            chat.id,
            session,
            note=f"Выбран вариант {idx + 1}.",
        )
        return

    if data == CB_OWN:
        session.waiting_for = "manual_text"
        await context.bot.send_message(chat_id=chat.id, text="Пришли свой текст поста одним сообщением.")
        return

    if data == CB_REFINE:
        if not _normalize_text(session.current_text):
            await context.bot.send_message(chat_id=chat.id, text="Сначала выбери вариант или пришли свой текст.")
            return
        session.waiting_for = "edit_instruction"
        await context.bot.send_message(chat_id=chat.id, text="Напиши инструкцию для доработки текста.")
        return

    if data == CB_BACK:
        session.waiting_for = None
        await context.bot.send_message(
            chat_id=chat.id,
            text=_variants_text(session.variants),
            reply_markup=_variants_keyboard(session.session_key),
        )
        return

    if data == CB_CANCEL:
        _cancel_timeout_job(context.job_queue, session)
        if session.source_mode == "daily_auto":
            AUTO_CANCELLED_DATES.add(session.post_date.isoformat())
        _drop_session(chat.id)
        if session.source_mode == "daily_auto":
            await context.bot.send_message(
                chat_id=chat.id,
                text="Сценарий отменён. Автопубликации по таймауту сегодня не будет.",
            )
        else:
            await context.bot.send_message(chat_id=chat.id, text="Сценарий отменён.")
        return

    if data == CB_PUBLISH:
        existing = await repository.get_post_by_date(config.DB_PATH, session.post_date)
        if existing and session.source_mode != "prepare_force":
            _cancel_timeout_job(context.job_queue, session)
            _drop_session(chat.id)
            await context.bot.send_message(
                chat_id=chat.id,
                text="Пост за сегодня уже опубликован. Текущая сессия закрыта.",
            )
            return
        if not _normalize_text(session.current_text):
            await context.bot.send_message(chat_id=chat.id, text="Нет текста для публикации.")
            return

        try:
            approval_status = (
                repository.APPROVAL_MANUAL_FULL
                if session.draft_source.startswith("manual")
                else repository.APPROVAL_APPROVED
            )
            draft_source = (
                "prepare_force" if session.source_mode == "prepare_force" else session.draft_source
            )
            status = await _publish_session_text(
                context.bot,
                session=session,
                raw_text=session.current_text,
                approval_status=approval_status,
                draft_source=draft_source,
            )
        except Exception:
            log.exception("Manual publish failed")
            await context.bot.send_message(
                chat_id=chat.id,
                text="Не удалось отправить пост в канал. Сессия сохранена, можно попробовать ещё раз.",
            )
            return

        _cancel_timeout_job(context.job_queue, session)
        _drop_session(chat.id)
        if status == "published":
            await context.bot.send_message(chat_id=chat.id, text="Опубликовано в канал и сохранено в БД.")
        else:
            await context.bot.send_message(chat_id=chat.id, text="Пост за сегодня уже опубликован. Повтор не делал.")
        return

    await context.bot.send_message(
        chat_id=chat.id,
        text="Неизвестное действие. Запусти /prepare и используй актуальные кнопки.",
    )


async def on_admin_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_chat or not update.message:
        return
    if not _require_admin(update):
        return
    if update.effective_chat.type != "private":
        return
    message_text = (update.message.text or "").strip()
    if not message_text:
        return

    session = _get_session(update.effective_chat.id)
    if not session or not session.waiting_for:
        if session and not session.waiting_for:
            await update.message.reply_text(
                "Сейчас не жду текст. Используй кнопки под последним сообщением или /cancel."
            )
        return

    if session.waiting_for == "manual_text":
        session.current_text = message_text
        session.preview_text = ""
        session.waiting_for = None
        session.draft_source = "manual_text"
        await _send_preview_message(context.bot, update.effective_chat.id, session, note="Использован ваш текст.")
        return

    if session.waiting_for == "edit_instruction":
        session.waiting_for = None
        refined, provider, refine_status = await _safe_refine_text(
            day_name=session.day_name,
            base_text=session.current_text,
            instruction=message_text,
            preferred_provider=session.ai_provider,
        )
        session.current_text = refined
        session.ai_provider = provider
        if refine_status == "updated":
            if session.draft_source.startswith("manual"):
                session.draft_source = "manual_refined"
            else:
                session.draft_source = "ai_refined"

        if refine_status == "updated":
            note = f"Текст доработан ({provider})."
        elif refine_status == "unchanged":
            note = "AI вернул ту же версию текста, изменений нет."
        else:
            note = "Не удалось применить доработку, оставил предыдущий текст."
        await _send_preview_message(
            context.bot,
            update.effective_chat.id,
            session,
            note=note,
        )
        return


async def run_today_post(bot: Optional[Bot] = None) -> None:
    """Один автопост на сегодня: сгенерировать, отправить, сохранить в БД."""
    today = today_msk()
    day_name = today_weekday_ru()

    # Уже постили на сегодня?
    existing = await repository.get_post_by_date(config.DB_PATH, today)
    if existing:
        log.info("Пост на сегодня уже есть, пропуск. post_date=%s", today)
        return

    variants, provider = await _safe_generate_variants(day_name, count=1)
    raw_text = variants[0] if variants else f"Сегодня {day_name}."
    plain_text, html_text = _to_final_post_formats(raw_text, day_name, post_date=today)

    send_bot = bot or Bot(token=config.BOT_TOKEN)
    sent_message = await _send_to_channel(send_bot, html_text)
    sent_at = _to_utc_iso(sent_message.date if sent_message.date.tzinfo else sent_message.date.replace(tzinfo=timezone.utc))

    await repository.insert_post(
        config.DB_PATH,
        post_date=today,
        day_of_week=day_name,
        message_text=plain_text,
        approval_status=repository.APPROVAL_AUTO,
        ai_provider=provider,
        draft_source="auto",
        sent_at=sent_at,
        channel_message_id=sent_message.message_id if sent_message else None,
    )
    log.info("Автопост отправлен (%s): %s", provider, plain_text[:60])


def _schedule_next_daily_review(app: Application) -> None:
    """Планирует следующий daily review на 07:00 Moscow (через run_once)."""
    if not app or not app.job_queue:
        return
    next_msk = _next_auto_review_at()
    next_utc = next_msk.astimezone(timezone.utc)
    app.job_queue.run_once(daily_job, when=next_utc)
    log.info("Следующий daily review запланирован на %s Moscow", next_msk.strftime("%H:%M %d.%m"))


def next_run_at() -> datetime:
    """Следующий запуск — сегодня или завтра в POST_HOUR:POST_MINUTE (Europe/Moscow)."""
    now = now_msk()
    target = now.replace(hour=config.POST_HOUR, minute=config.POST_MINUTE, second=0, microsecond=0)
    if now >= target:
        target += timedelta(days=1)
    return target


async def scheduler_loop() -> None:
    """Бесконечный цикл: ждём следующего времени поста и выполняем run_today_post."""
    await repository.ensure_db(config.DB_PATH)
    while True:
        at = next_run_at()
        log.info("Следующий пост запланирован на %s", at)
        delay = (at - now_msk()).total_seconds()
        if delay > 0:
            await asyncio.sleep(delay)
        try:
            await run_today_post()
        except Exception as e:
            log.exception("Ошибка при отправке поста: %s", e)


async def daily_job(context) -> None:
    """Ежедневный запуск review-сценария для review-admin (07:00 Moscow)."""
    try:
        chat_id = config.review_admin_chat_id()
        if not chat_id:
            await run_today_post(bot=context.bot)
            _schedule_next_daily_review(context.application)
            return
        today = today_msk()
        if today.isoformat() in AUTO_CANCELLED_DATES:
            log.info("Daily review skipped: auto-publish cancelled by admin for %s", today)
            _schedule_next_daily_review(context.application)
            return
        existing = await repository.get_post_by_date(config.DB_PATH, today)
        if existing:
            log.info("Daily review skipped: post already exists for %s", today)
            _schedule_next_daily_review(context.application)
            return
        candidate = await _latest_unresolved_candidate_for_today()
        if candidate:
            await context.bot.send_message(
                chat_id=chat_id,
                text="Есть неподтверждённое сообщение в канале за сегодня. "
                "Ответь на карточку с кнопками (Да/Нет/Подобрать варианты) или /status, /prepare.",
            )
            _schedule_next_daily_review(context.application)
            return
        ok, reason = await _start_review_session(
            context.bot,
            chat_id=chat_id,
            post_date=today,
            is_auto=True,
            job_queue=context.job_queue,
        )
        if not ok:
            log.info("Daily review skipped: %s", reason)
        _schedule_next_daily_review(context.application)
    except Exception as e:
        log.exception("Ошибка при отправке поста: %s", e)
        _schedule_next_daily_review(context.application)


def main() -> None:
    if not config.BOT_TOKEN or not config.CHANNEL_ID:
        log.error("Задайте SHOZA_BOT_TOKEN и SHOZA_CHANNEL_ID в .env")
        sys.exit(1)
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    # Запуск один раз (для теста): python run.py once
    if len(sys.argv) > 1 and sys.argv[1].strip().lower() == "once":
        asyncio.run(_run_once())
        return
    # С админом: бот слушает команды и по расписанию постит (одна точка входа)
    if config.admin_chat_ids():
        _run_with_bot()
    else:
        asyncio.run(scheduler_loop())


def _run_with_bot() -> None:
    """Polling + админские команды + ежедневный пост по расписанию."""
    app = (
        Application.builder()
        .token(config.BOT_TOKEN)
        .post_init(_post_init)
        .build()
    )
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("time", cmd_time))
    app.add_handler(CommandHandler("prepare", cmd_prepare))
    app.add_handler(CommandHandler("prepare_force", cmd_prepare_force))
    app.add_handler(CommandHandler("cancel", cmd_cancel))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_admin_text))
    app.add_handler(MessageHandler(filters.UpdateType.CHANNEL_POST, on_channel_post))
    _schedule_next_daily_review(app)
    interval_sec = max(60, config.CHANNEL_CHECK_INTERVAL_MINUTES * 60)
    first_delay = max(10, config.CHANNEL_CHECK_FIRST_DELAY_SECONDS)
    app.job_queue.run_repeating(
        channel_check_job,
        interval=interval_sec,
        first=first_delay,
        name="channel_hourly_check",
    )
    log.info(
        "Бот запущен. Команды (admin): /start, /help, /status, /time, /prepare, /prepare_force, /cancel. "
        "Авто-review: %02d:%02d Moscow, таймаут %d мин. Проверка канала: каждые %d мин.",
        config.POST_HOUR,
        config.POST_MINUTE,
        config.REVIEW_TIMEOUT_MINUTES,
        config.CHANNEL_CHECK_INTERVAL_MINUTES,
    )
    app.run_polling(
        drop_pending_updates=True,
        allowed_updates=[Update.MESSAGE, Update.CALLBACK_QUERY, Update.CHANNEL_POST],
    )


async def channel_check_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Периодическая проверка: есть ли неподтверждённый кандидат за сегодня — спросить review-admin один раз."""
    chat_id = config.review_admin_chat_id()
    if not chat_id:
        return
    candidate = await repository.get_latest_channel_candidate_for_date(
        config.DB_PATH,
        today_msk(),
        statuses=(repository.OBS_STATUS_NEW,),
    )
    if not candidate:
        return
    intro = "Кажется, в канале сегодня появилось сообщение, которого нет у меня в базе. Это считать постом за сегодня?"
    await _notify_manual_candidate(
        context.bot,
        chat_id,
        candidate,
        intro=intro,
        mark_as_asked=True,
    )


async def on_channel_post(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Получение поста из канала: сохраняем в observations, если сегодня и похоже на пост."""
    msg = update.channel_post
    chat = update.effective_chat
    if not msg or not chat or not _is_target_channel(chat):
        return
    msg_dt = msg.date if msg.date.tzinfo else msg.date.replace(tzinfo=timezone.utc)
    observed_date = _to_moscow(msg_dt).date()
    if observed_date != today_msk():
        return
    text = _extract_channel_text(msg)
    if not _looks_like_post_candidate(text):
        return
    existing = await repository.get_post_by_channel_message_id(config.DB_PATH, msg.message_id)
    if existing:
        return
    channel_username = getattr(chat, "username", None)
    username_str = f"@{channel_username}" if channel_username else None
    await repository.upsert_channel_observation(
        config.DB_PATH,
        channel_chat_id=str(chat.id),
        channel_username=username_str,
        message_id=msg.message_id,
        message_date_utc=_to_utc_iso(msg_dt),
        observed_date_local=observed_date,
        weekday_local=weekday_ru(observed_date),
        message_text=text,
    )
    log.info("Channel observation saved: msg_id=%s date=%s", msg.message_id, observed_date.isoformat())


async def _post_init(app: Application) -> None:
    await repository.ensure_db(config.DB_PATH)


async def _run_once() -> None:
    """Отправить один пост прямо сейчас (для проверки механики)."""
    await repository.ensure_db(config.DB_PATH)
    await run_today_post()


if __name__ == "__main__":
    main()
