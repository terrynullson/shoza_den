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
            "Ты пишешь короткие посты для Telegram-канала на русском языке. "
            "Стиль: живой, лёгкий, немного абсурдный, без токсичности."
        )
        user_prompt = (
            f"Сгенерируй {target_count} разных коротких вариантов поста про то, что сегодня {day_name}. "
            "Верни только JSON-массив строк, без markdown-блоков и без пояснений. "
            "Каждый вариант должен явно содержать слово с днём недели."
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
            "Ты редактируешь короткий пост для Telegram-канала на русском языке. "
            "Верни только итоговый текст без пояснений."
        )
        user_prompt = (
            "Исходный текст:\n"
            f"{text}\n\n"
            "Инструкция редактора:\n"
            f"{task}\n\n"
            f"Важно: это пост про сегодняшний день ({day_name}), сохрани смысл."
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
