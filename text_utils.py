# -*- coding: utf-8 -*-
import html
import json
import re
from typing import List


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


def ensure_day_present(text: str, day_name: str) -> str:
    pattern = rf"(?i)\b{re.escape(day_name)}\b"
    if re.search(pattern, text):
        return text
    if not text:
        return f"Сегодня {day_name}."
    return f"Сегодня {day_name}. {text}"


def to_final_post_formats(raw_text: str, day_name: str) -> tuple[str, str]:
    """
    Возвращает:
    - plain_text для хранения в БД;
    - html_text для отправки в Telegram с обязательным жирным днём недели.
    """
    plain = ensure_day_present(normalize_text(raw_text), day_name)
    pattern = rf"(?i)\b{re.escape(day_name)}\b"
    match = re.search(pattern, plain)
    if not match:
        plain = f"Сегодня {day_name}. {plain}".strip()
        match = re.search(pattern, plain)
    if not match:
        return plain, html.escape(plain)

    before = html.escape(plain[:match.start()])
    day = html.escape(match.group(0))
    after = html.escape(plain[match.end():])
    return plain, f"{before}<b>{day}</b>{after}"


def cb_data(session_key: str, action: str) -> str:
    return f"{session_key}|{action}"


def parse_cb_data(payload: str) -> tuple[str, str]:
    if "|" not in payload:
        return "", payload
    return payload.split("|", 1)


def extract_variants_from_text(raw: str, count: int) -> List[str]:
    cleaned = (raw or "").strip()
    if not cleaned:
        return []

    fenced_match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if fenced_match:
        cleaned = fenced_match.group(1).strip()

    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, list):
            return [str(item).strip() for item in parsed if str(item).strip()][:count]
    except Exception:
        pass

    json_array_match = re.search(r"(\[[\s\S]*\])", cleaned)
    if json_array_match:
        try:
            parsed = json.loads(json_array_match.group(1))
            if isinstance(parsed, list):
                return [str(item).strip() for item in parsed if str(item).strip()][:count]
        except Exception:
            pass

    lines = [line.strip(" -\t") for line in cleaned.splitlines() if line.strip()]
    items: List[str] = []
    for line in lines:
        normalized = re.sub(r"^\d+[.)]\s*", "", line).strip()
        normalized = normalized.strip('"')
        if normalized:
            items.append(normalized)
    return items[:count]
