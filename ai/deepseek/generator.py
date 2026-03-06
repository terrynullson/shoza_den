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
            "Ты пишешь микропосты для Telegram-канала про день недели. "
            "Базовый стиль обязателен: коротко, абсурдно, разговорно, мемно, иногда саркастично. "
            "Без токсичности, без политики, без морализаторства."
        )
        user_prompt = (
            f"Сгенерируй {target_count} разных вариантов про {day_name}. "
            "Жёсткие правила:\n"
            "1) Каждый вариант очень короткий: одна строка или две короткие фразы.\n"
            "2) Абсурд обязателен в каждом варианте.\n"
            "3) День недели упоминается естественно и живо.\n"
            "4) Можно сленг, иронию, сарказм, нелепость.\n"
            "5) Запрещено: официальность, мотивационные фразы, литературная аккуратность, длинные тексты.\n"
            "6) Иногда можно фразу на другом языке. Если другой язык есть, сразу добавляй в этой же строке "
            "краткую пометку в скобках вида '(язык: перевод)'.\n"
            "7) Не добавляй p.s. про праздники — это будет добавлено отдельно системой.\n"
            "Верни только JSON-массив строк, без markdown и без пояснений."
        )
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
            "Ты редактируешь короткий абсурдный пост для Telegram-канала. "
            "Сохраняй живой странный вайб и не выпрямляй текст в нейтральный."
        )
        user_prompt = (
            "Исходный текст:\n"
            f"{text}\n\n"
            "Инструкция редактора:\n"
            f"{task}\n\n"
            f"Важно: это пост про сегодняшний день ({day_name}), сохрани смысл и упоминание дня недели.\n"
            "Жёсткие правила:\n"
            "- оставь текст очень коротким;\n"
            "- абсурд обязателен;\n"
            "- без официальности и без мотивационных фраз;\n"
            "- если добавляешь иностранную фразу, рядом должна быть пометка '(язык: перевод)';\n"
            "- верни только итоговый текст, без комментариев."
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
