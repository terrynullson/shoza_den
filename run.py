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
from datetime import date, datetime, timedelta, time
from typing import List, Optional

from dotenv import load_dotenv
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, Update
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
    return WEEKDAYS[date.today().weekday()]


def _is_admin_chat(chat_id: Optional[int]) -> bool:
    return bool(chat_id) and bool(config.ADMIN_CHAT_ID) and str(chat_id) == config.ADMIN_CHAT_ID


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
                InlineKeyboardButton("Отмена", callback_data=_cb_data(session_key, CB_CANCEL)),
            ],
        ]
    )


def _variants_text(variants: List[str]) -> str:
    lines = ["Выбери вариант поста за сегодня:"]
    for idx, item in enumerate(variants[:5], 1):
        lines.append(f"{idx}. {_normalize_text(item)}")
    return "\n".join(lines)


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


async def _send_to_channel(bot: Bot, html_text: str) -> None:
    # Небольшой retry на случай коротких сетевых сбоев.
    last_error: Optional[Exception] = None
    for attempt in range(1, 4):
        try:
            await bot.send_message(
                chat_id=config.CHANNEL_ID,
                text=html_text,
                parse_mode=ParseMode.HTML,
            )
            return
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
        if existing:
            return "already_posted"

        plain_text, html_text = _to_final_post_formats(raw_text, session.day_name, post_date=session.post_date)
        await _send_to_channel(bot, html_text)
        await repository.insert_post(
            config.DB_PATH,
            post_date=session.post_date,
            day_of_week=session.day_name,
            message_text=plain_text,
            approval_status=approval_status,
            ai_provider=session.ai_provider,
            draft_source=draft_source,
            sent_at=datetime.utcnow().isoformat() + "Z",
        )
        return "published"


async def _start_review_session(
    bot: Bot,
    chat_id: int,
    post_date: date,
    is_auto: bool,
    job_queue=None,
) -> tuple[bool, str]:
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
    session = AdminSession(
        session_key=token_hex(4),
        post_date=post_date,
        day_name=day_name,
        variants=variants,
        ai_provider=provider,
        source_mode="daily_auto" if is_auto else "manual_prepare",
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


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_chat or not update.message:
        return
    if not _require_admin(update):
        await update.message.reply_text("Команда недоступна.")
        return

    today = date.today()
    existing = await repository.get_post_by_date(config.DB_PATH, today)
    if existing:
        await update.message.reply_text(
            f"ОК. Сегодня {today_weekday_ru()}. Пост уже опубликован."
        )
        return
    await update.message.reply_text(
        f"ОК. Сегодня {today_weekday_ru()}. Провайдер: {config.AI_PROVIDER}. "
        "Пост за сегодня ещё не опубликован."
    )


async def cmd_prepare(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_chat or not update.message:
        return
    if not _require_admin(update):
        await update.message.reply_text("Команда недоступна.")
        return
    if update.effective_chat.type != "private":
        await update.message.reply_text("Подготовку поста запускай только в личке с ботом.")
        return
    try:
        ok, reason = await _start_review_session(
            context.bot,
            chat_id=update.effective_chat.id,
            post_date=date.today(),
            is_auto=False,
            job_queue=context.job_queue,
        )
    except Exception:
        log.exception("Failed to generate variants")
        await update.message.reply_text("Не удалось подготовить варианты поста. Попробуй позже.")
        return
    if not ok:
        active = _get_session(update.effective_chat.id)
        if active and active.post_date == date.today():
            await update.message.reply_text(
                f"{reason} Заверши текущую сессию или нажми /cancel.",
                reply_markup=_variants_keyboard(active.session_key),
            )
        else:
            await update.message.reply_text(reason)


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

    session = _get_session(chat.id)
    if not session:
        existing_today = await repository.get_post_by_date(config.DB_PATH, date.today())
        if existing_today:
            await query.answer("Сценарий уже завершён: пост за сегодня опубликован.", show_alert=True)
        else:
            await query.answer("Сценарий неактивен. Запусти /prepare снова.", show_alert=True)
        return

    payload = query.data or ""
    cb_session_key, data = _parse_cb_data(payload)
    if cb_session_key != session.session_key:
        await query.answer("Эта кнопка устарела. Используй актуальное сообщение.", show_alert=True)
        return
    await query.answer()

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
        if existing:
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
            status = await _publish_session_text(
                context.bot,
                session=session,
                raw_text=session.current_text,
                approval_status=approval_status,
                draft_source=session.draft_source,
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
    today = date.today()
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
    await _send_to_channel(send_bot, html_text)
    sent_at = datetime.utcnow().isoformat() + "Z"

    await repository.insert_post(
        config.DB_PATH,
        post_date=today,
        day_of_week=day_name,
        message_text=plain_text,
        approval_status=repository.APPROVAL_AUTO,
        ai_provider=provider,
        draft_source="auto",
        sent_at=sent_at,
    )
    log.info("Автопост отправлен (%s): %s", provider, plain_text[:60])


def next_run_at() -> datetime:
    """Следующий запуск — сегодня или завтра в POST_HOUR:POST_MINUTE (локальное время)."""
    now = datetime.now()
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
        delay = (at - datetime.now()).total_seconds()
        if delay > 0:
            await asyncio.sleep(delay)
        try:
            await run_today_post()
        except Exception as e:
            log.exception("Ошибка при отправке поста: %s", e)


async def daily_job(context) -> None:
    """Ежедневный запуск review-сценария для админа."""
    try:
        if not config.ADMIN_CHAT_ID:
            await run_today_post(bot=context.bot)
            return
        chat_id = int(config.ADMIN_CHAT_ID)
        today = date.today()
        if today.isoformat() in AUTO_CANCELLED_DATES:
            log.info("Daily review skipped: auto-publish cancelled by admin for %s", today)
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
    except Exception as e:
        log.exception("Ошибка при отправке поста: %s", e)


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
    if config.ADMIN_CHAT_ID:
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
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("prepare", cmd_prepare))
    app.add_handler(CommandHandler("cancel", cmd_cancel))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_admin_text))
    app.job_queue.run_daily(daily_job, time=time(config.POST_HOUR, config.POST_MINUTE))
    log.info(
        "Бот запущен. Команды в личке (только admin): /status, /prepare, /cancel. "
        "Авто-review: %02d:%02d, таймаут %d мин.",
        config.POST_HOUR,
        config.POST_MINUTE,
        config.REVIEW_TIMEOUT_MINUTES,
    )
    app.run_polling(drop_pending_updates=True)


async def _post_init(app: Application) -> None:
    await repository.ensure_db(config.DB_PATH)


async def _run_once() -> None:
    """Отправить один пост прямо сейчас (для проверки механики)."""
    await repository.ensure_db(config.DB_PATH)
    await run_today_post()


if __name__ == "__main__":
    main()
