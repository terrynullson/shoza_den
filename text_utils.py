# -*- coding: utf-8 -*-
import html
import json
import re
from datetime import date
from typing import List


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


def ensure_lowercase_start(text: str) -> str:
    """Все тексты канала начинаются с маленькой буквы."""
    if not text or not text[0].isalpha():
        return text
    return text[0].lower() + text[1:]


def ensure_day_present(text: str, day_name: str) -> str:
    pattern = rf"(?i)\b{re.escape(day_name)}\b"
    if re.search(pattern, text):
        return text
    if not text:
        return f"сегодня {day_name}."
    return f"сегодня {day_name}. {text}"


HOLIDAY_PS_BY_DATE: dict[tuple[int, int], List[str]] = {
    (1, 1): [
        "p.s. с новым годом. оливье уже смотрит на тебя.",
    ],
    (2, 14): [
        "p.s. с днём влюблённых. люби хотя бы свой чайник.",
    ],
    (3, 1): [
        "p.s. с днём кошек. мурчи уверенно.",
    ],
    (3, 8): [
        "p.s. с праздником, дамы. с международным женским днём.",
    ],
    (4, 1): [
        "p.s. с днём смеха. можно официально нести чушь.",
    ],
    (5, 1): [
        "p.s. с первым мая. шашлык где-то рядом, держись.",
    ],
    (6, 1): [
        "p.s. с днём защиты детей. внутреннего тоже береги.",
    ],
    (10, 31): [
        "p.s. хэллоуин. если тень странная — это нормально.",
    ],
    (12, 31): [
        "p.s. с наступающим. салаты уже в боевой готовности.",
    ],
}


def _stable_index(seed: str, length: int) -> int:
    if length <= 1:
        return 0
    return sum(ord(ch) for ch in seed) % length


def get_holiday_ps(post_date: date, base_text: str = "") -> str:
    variants = HOLIDAY_PS_BY_DATE.get((post_date.month, post_date.day))
    if not variants:
        return ""
    idx = _stable_index(f"{post_date.isoformat()}|{base_text}", len(variants))
    return variants[idx]


def to_final_post_formats(raw_text: str, day_name: str, post_date: date | None = None) -> tuple[str, str]:
    """
    Возвращает:
    - plain_text для хранения в БД;
    - html_text для отправки в Telegram с обязательным жирным днём недели.
    """
    plain = ensure_day_present(normalize_text(raw_text), day_name)
    plain = ensure_lowercase_start(plain)
    effective_date = post_date or date.today()
    holiday_ps = get_holiday_ps(effective_date, plain)
    if holiday_ps and "p.s." not in plain.lower():
        plain = f"{plain}\n{holiday_ps}"

    pattern = rf"(?i)\b{re.escape(day_name)}\b"
    match = re.search(pattern, plain)
    if not match:
        plain = ensure_lowercase_start(f"сегодня {day_name}. {plain}".strip())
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
