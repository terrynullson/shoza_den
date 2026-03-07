# -*- coding: utf-8 -*-
"""
DeepSeek — рабочая интеграция с API chat/completions.
Генерация вариантов и доработка выбранного текста по инструкции админа.
"""
from typing import List

import httpx

from ..interface import TextGenerator
from text_utils import extract_variants_from_text


class DeepSeekGenerator(TextGenerator):
    """Генератор через DeepSeek API."""

    def __init__(
        self,
        api_key: str = "",
        model: str = "deepseek-chat",
        base_url: str = "https://api.deepseek.com",
        timeout_seconds: float = 25.0,
        **kwargs,
    ):
        self._api_key = api_key
        self._model = model
        self._base_url = (base_url or "https://api.deepseek.com").rstrip("/")
        self._timeout = timeout_seconds

    async def generate_variants(self, day_name: str, count: int = 5) -> List[str]:
        if not self._api_key:
            raise RuntimeError("DeepSeek API key is not configured.")

        target_count = max(1, count)
        system_prompt = (
            "Ты — голос Telegram-канала про день недели. Персона: умный, ироничный, слегка уставший, "
            "наблюдательный, с вайбом стендапера и лёгким внутренним хаосом. Не «бот шутит», а живая странная реплика. "
            "Абсурд обязателен всегда — это ядро, не опция. Тон: разговорный, короткий, местами мемно, "
            "бытово-философский, тонко смешной. Без токсичности, грубости, депрессии, пошлости, официальности и мотивационок."
        )
        user_prompt = (
            f"Сгенерируй {target_count} разных вариантов про {day_name}. Жёсткие правила:\n"
            "1) Каждый вариант начинается с маленькой буквы. Всегда.\n"
            "2) День недели («{day_name}») обязан быть в тексте, но не ставь его в начало в большинстве вариантов. "
            "Встраивай в середину, конец, поворот мысли, обрывок реплики, неожиданную ассоциацию.\n"
            "3) Длина: одна строка или 1–2 очень короткие фразы.\n"
            "4) Абсурд в каждом варианте. Ирония, бытовой сюр, странная метафора, недосказанность — да. "
            "Шаблоны вроде «{day_name} — это день, когда…» — нет.\n"
            "5) Иностранная вставка (редко): фраза на другом языке остаётся в тексте. Помету перевода дай отдельно — в той же строке в скобках в формате (сокр. языка, «перевод»), например (франц., «такова жизнь») или (ит., «мама мия»). Система выведет помету отдельной строкой курсивом. Не добавляй помету, если в тексте нет иностранной фразы.\n"
            "6) Не добавляй p.s. про праздники — система добавит сама.\n"
            "7) Запрещено: деловой тон, литературная выровненность, законченное «объясняющее» высказывание.\n"
            "Верни только JSON-массив строк, без markdown и без пояснений."
        ).format(day_name=day_name)
        raw = await self._chat(system_prompt, user_prompt, temperature=1.0)
        variants = self._extract_variants(raw, target_count)
        if not variants:
            raise RuntimeError("DeepSeek returned empty variants.")
        return variants[:target_count]

    async def refine_text(self, day_name: str, base_text: str, instruction: str) -> str:
        if not self._api_key:
            raise RuntimeError("DeepSeek API key is not configured.")
        text = (base_text or "").strip()
        task = (instruction or "").strip()
        if not text:
            return ""
        if not task:
            return text

        system_prompt = (
            "Ты редактируешь короткий абсурдный пост для Telegram-канала. Голос: живой, разговорный, ироничный, абсурдный. "
            "Не выпрямляй текст, не делай его «правильнее» или литературнее. Сохраняй и усили абсурд и разговорность."
        )
        user_prompt = (
            "Исходный текст:\n"
            f"{text}\n\n"
            "Инструкция редактора:\n"
            f"{task}\n\n"
            f"Пост про {day_name}: сохрани упоминание дня и общий смысл. Правила: текст короткий; начинается с маленькой буквы; "
            "абсурд не ослаблять; не делать тон официальным; иностранная помета в формате (язык., «перевод») только если в тексте есть фраза на этом языке.\n"
            "Верни только итоговый текст, без комментариев."
        )
        refined = (await self._chat(system_prompt, user_prompt, temperature=0.8)).strip()
        if not refined:
            raise RuntimeError("DeepSeek returned empty refined text.")
        return refined

    async def _chat(self, system_prompt: str, user_prompt: str, temperature: float) -> str:
        payload = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": temperature,
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        timeout = httpx.Timeout(timeout=self._timeout, connect=min(self._timeout, 10.0))

        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(
                    f"{self._base_url}/chat/completions",
                    headers=headers,
                    json=payload,
                )
                response.raise_for_status()
                data = response.json()
        except httpx.TimeoutException as exc:
            raise RuntimeError("DeepSeek request timeout.") from exc
        except httpx.HTTPStatusError as exc:
            body = (exc.response.text or "").strip()
            snippet = body[:300]
            raise RuntimeError(
                f"DeepSeek HTTP {exc.response.status_code}: {snippet}"
            ) from exc
        except httpx.RequestError as exc:
            raise RuntimeError(f"DeepSeek request error: {exc}") from exc
        except ValueError as exc:
            raise RuntimeError("DeepSeek returned invalid JSON.") from exc

        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError("DeepSeek response has no choices.")
        content = choices[0].get("message", {}).get("content", "")
        return str(content or "").strip()

    def _extract_variants(self, raw: str, count: int) -> List[str]:
        return extract_variants_from_text(raw, count)
