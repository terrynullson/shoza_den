import os
import sys
import unittest
from datetime import date


PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import text_utils  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
