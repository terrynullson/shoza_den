# Telegram Day-of-Week Service

Сервис раз в день отправляет в Telegram-канал сообщение с текущим днём недели.
Время отправки выбирается **случайно каждый день** в заданном окне часов.

## Что уже готово
- Ежедневная отправка в случайное время.
- Сообщение вида `Сегодня <день недели>.`
- Настройка через `.env`.
- Точка расширения под AI уже заложена в `build_message()`.

## Быстрый запуск

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python app/main.py
```

## Настройки

| Переменная | Описание |
|---|---|
| `TELEGRAM_BOT_TOKEN` | Токен бота от BotFather |
| `TELEGRAM_CHANNEL_ID` | ID/username канала (например `@my_channel`) |
| `TIMEZONE` | Часовой пояс (например `Europe/Moscow`) |
| `WINDOW_START_HOUR` | Начало окна отправки, включительно |
| `WINDOW_END_HOUR` | Конец окна отправки, не включительно |
| `LOG_LEVEL` | Уровень логирования |

## Подготовка Telegram
1. Создай бота через BotFather.
2. Добавь бота в канал.
3. Выдай боту права на отправку сообщений.
4. Укажи `TELEGRAM_CHANNEL_ID` и токен в `.env`.

## Куда добавлять AI
В файле `app/main.py` в функции `build_message(now)` можно добавить генерацию дополнительной "забавной информации" от AI и склеивать её с днём недели.
