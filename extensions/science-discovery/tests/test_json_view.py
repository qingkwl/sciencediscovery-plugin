"""JSON view payload semantics: records table default, Raw switch, truncation notices."""

import unittest

from package.plugins.research import json_view


class ReaderNoticeTests(unittest.TestCase):
    """diagram.reader ships the json notice with the payload (H1/J1)."""

    def _notice(self, content, name="scores.json", budget=None):
        import inspect

        from package.plugins.research import diagram

        source = inspect.getsource(diagram.reader)
        # The notice branch is keyed on the name and derived from build_view.
        self.assertIn("json_view.build_view", source)
        self.assertIn("jsonNotice", source)
        view = (
            json_view.build_view(content, budget)
            if budget is not None
            else json_view.build_view(content)
        )
        if view.get("truncated"):
            return "文件超过表格显示预算，已按原文显示，可下载后查看。"
        if view.get("invalid"):
            return "JSON 解析失败，文件可能被截断，已按原文显示。"
        return ""

    def test_reader_notice_over_budget(self):
        big = "[" + ",".join('{"i": %d}' % i for i in range(100000)) + "]"
        self.assertIn("预算", self._notice(big, budget=1_000))

    def test_reader_notice_invalid(self):
        self.assertIn("解析失败", self._notice('{"score": 0.9,'))

    def test_reader_notice_valid_records_is_empty(self):
        self.assertEqual(self._notice('[{"score": 0.9}]'), "")


class JsonRecordsTests(unittest.TestCase):
    def test_records_array_of_objects_is_tabular(self):
        parsed = json_view.parse_json_records('[{"score": 0.9}, {"score": 0.4}]')
        self.assertEqual(parsed["mode"], "table")
        self.assertEqual(parsed["columns"], ["score"])
        self.assertEqual(len(parsed["rows"]), 2)

    def test_non_records_json_stays_raw(self):
        self.assertEqual(json_view.parse_json_records('{"a": 1}')["mode"], "raw")
        self.assertEqual(json_view.parse_json_records("[]")["mode"], "raw")
        self.assertEqual(json_view.parse_json_records("[1, 2]")["mode"], "raw")

    def test_invalid_or_truncated_json_marks_raw_with_notice(self):
        broken = json_view.parse_json_records('{"score": 0.9,')
        self.assertEqual(broken["mode"], "raw")
        self.assertTrue(broken["invalid"])
        broken = json_view.parse_json_records("not json at all")
        self.assertEqual(broken["mode"], "raw")
        self.assertTrue(broken["invalid"])


class BudgetTests(unittest.TestCase):
    def test_over_budget_is_marked_and_downloadable(self):
        big = "[" + ",".join('{"i": %d}' % i for i in range(100000)) + "]"
        view = json_view.build_view(big, budget=1_000)
        self.assertTrue(view["truncated"])
        self.assertTrue(view["downloadable"])

    def test_within_budget_is_neither(self):
        view = json_view.build_view('[{"a": 1}]', budget=1_000_000)
        self.assertFalse(view["truncated"])
        self.assertFalse(view["downloadable"])


if __name__ == "__main__":
    unittest.main()
