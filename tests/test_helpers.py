import os
import sys
import unittest
from datetime import date
from zoneinfo import ZoneInfo

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

# Минимальный env для импорта run (без реального бота)
os.environ.setdefault("SHOZA_BOT_TOKEN", "test:token")
os.environ.setdefault("SHOZA_CHANNEL_ID", "@test")

import text_utils  # noqa: E402
import run  # noqa: E402


class TestFormatting(unittest.TestCase):
    def test_day_is_bold_and_html_safe(self):
        plain, html_text = text_utils.to_final_post_formats('вот <b>сырой</b> текст', "понедельник")
        self.assertIn("понедельник", plain.lower())
        self.assertIn("<b>понедельник</b>", html_text.lower())
        self.assertIn("&lt;b&gt;сырой&lt;/b&gt;", html_text)

    def test_day_is_added_when_missing(self):
        plain, html_text = text_utils.to_final_post_formats("короткий пост", "вторник")
        self.assertIn("вторник", plain.lower())
        self.assertIn("<b>вторник</b>", html_text.lower())

    def test_holiday_ps_is_added(self):
        plain, html_text = text_utils.to_final_post_formats(
            "эх, суббота, проснулся как легенда",
            "суббота",
            post_date=date(2026, 3, 8),
        )
        self.assertIn("p.s.", plain.lower())
        self.assertIn("международным женским днём", plain.lower())
        self.assertIn("p.s.", html_text.lower())

    def test_no_holiday_ps_on_regular_day(self):
        plain, _ = text_utils.to_final_post_formats(
            "эх, среда, где мой телепорт",
            "среда",
            post_date=date(2026, 3, 9),
        )
        self.assertNotIn("p.s.", plain.lower())

    def test_ensure_lowercase_start(self):
        self.assertEqual(text_utils.ensure_lowercase_start("Суббота пришла"), "суббота пришла")
        self.assertEqual(text_utils.ensure_lowercase_start("уже строчная"), "уже строчная")
        self.assertEqual(text_utils.ensure_lowercase_start(""), "")
        self.assertEqual(text_utils.ensure_lowercase_start("  "), "  ")

    def test_final_post_starts_with_lowercase(self):
        plain, _ = text_utils.to_final_post_formats("нет дня в тексте", "пятница")
        self.assertTrue(plain[0].islower(), f"expected lowercase start, got: {plain[:50]}")


class TestLangPometa(unittest.TestCase):
    def test_extract_lang_pometa_inline(self):
        text, pometa = text_utils._extract_lang_pometa("mamma mia *(ит., «мама мия»)*, суббота")
        self.assertEqual(pometa, "ит., «мама мия»")
        self.assertIn("mamma mia", text)
        self.assertNotIn("ит.,", text)

    def test_extract_lang_pometa_no_pometa(self):
        text, pometa = text_utils._extract_lang_pometa("просто суббота и никакого французского")
        self.assertIsNone(pometa)
        self.assertEqual(text, "просто суббота и никакого французского")

    def test_final_post_formats_pometa_on_separate_line(self):
        plain, html = text_utils.to_final_post_formats(
            "c'est la vie *(франц., «такова жизнь»)*, а вообще среда",
            "среда",
        )
        self.assertIn("c'est la vie", plain)
        self.assertNotIn("франц.", plain)
        self.assertIn("\n\n<i>", html)
        self.assertIn("</i>", html)
        self.assertIn("франц.", html)


class TestDeepSeekParsing(unittest.TestCase):
    def test_extract_variants_from_fenced_json(self):
        raw = '```json\n["a", "b", "c"]\n```'
        out = text_utils.extract_variants_from_text(raw, 3)
        self.assertEqual(out, ["a", "b", "c"])

    def test_extract_variants_from_numbered_lines(self):
        raw = "1) один\n2) два\n3) три"
        out = text_utils.extract_variants_from_text(raw, 2)
        self.assertEqual(out, ["один", "два"])


class TestCallbackParsing(unittest.TestCase):
    def test_parse_cb_data(self):
        key, action = text_utils.parse_cb_data("abcd1234|pick:2")
        self.assertEqual(key, "abcd1234")
        self.assertEqual(action, "pick:2")

    def test_parse_cb_data_without_separator(self):
        key, action = text_utils.parse_cb_data("legacy_payload")
        self.assertEqual(key, "")
        self.assertEqual(action, "legacy_payload")


class TestObservationCallback(unittest.TestCase):
    def test_parse_observation_cb_confirm(self):
        action, obs_id = run._parse_observation_cb("obs:confirm:123")
        self.assertEqual(action, "confirm")
        self.assertEqual(obs_id, 123)

    def test_parse_observation_cb_ignore(self):
        action, obs_id = run._parse_observation_cb("obs:ignore:456")
        self.assertEqual(action, "ignore")
        self.assertEqual(obs_id, 456)

    def test_parse_observation_cb_prepare(self):
        action, obs_id = run._parse_observation_cb("obs:prepare:789")
        self.assertEqual(action, "prepare")
        self.assertEqual(obs_id, 789)

    def test_parse_observation_cb_non_obs(self):
        action, obs_id = run._parse_observation_cb("session|pick:0")
        self.assertIsNone(action)
        self.assertIsNone(obs_id)

    def test_observation_cb_data_roundtrip(self):
        data = run._observation_cb_data("confirm", 42)
        self.assertTrue(data.startswith("obs:"))
        action, obs_id = run._parse_observation_cb(data)
        self.assertEqual(action, "confirm")
        self.assertEqual(obs_id, 42)


class TestTimezoneHelpers(unittest.TestCase):
    def test_now_msk_has_timezone(self):
        now = run.now_msk()
        self.assertIsNotNone(now.tzinfo)
        self.assertEqual(str(now.tzinfo), "Europe/Moscow")

    def test_today_msk_is_date(self):
        today = run.today_msk()
        self.assertIsInstance(today, date)

    def test_next_auto_review_at_future(self):
        next_run = run._next_auto_review_at()
        now = run.now_msk()
        self.assertGreaterEqual(
            (next_run - now).total_seconds(),
            -86400,
            "next review should be today or tomorrow",
        )


if __name__ == "__main__":
    unittest.main()
