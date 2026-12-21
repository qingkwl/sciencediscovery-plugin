"""The reader's run-file diff view for a file the turn created.

Upstream SD desktop ``app/turn-files-card.tsx`` + ``FileDiffView.tsx``: a
turn-files row opens its file's comparison; a created file shows the whole
content as additions with the path and the counts in the heading, and the
reader keeps the open action for files it cannot compare. The case names
follow ``file-diff.test.tsx`` ("calls a created file created, and draws a
one-sided comparison in one column").
"""

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from package.plugins.research import run_file_diff  # noqa: E402

NS = SimpleNamespace


class DiffViewTests(unittest.IsolatedAsyncioTestCase):
    """The panel the reader draws for state['reader'] = {'diff': …}."""

    async def asyncSetUp(self):
        from package.plugins.research import extension
        self.extension = extension
        self.run_file_diff = run_file_diff

    def diff_view(self, report, content=None):
        return self.extension.run_diff_view(report, content)

    def texts(self, tree):
        found = []
        stack = [tree]
        while stack:
            node = stack.pop(0)
            children = getattr(node, "children", None) or ()
            props = getattr(node, "props", None) or {}
            if getattr(node, "component", None) == "Text" and props.get("value"):
                found.append(props["value"])
            if getattr(node, "component", None) == "Tag" and isinstance(props.get("children"), str):
                found.append(props["children"])
            stack.extend(children)
        return found

    def test_draws_a_one_sided_comparison_in_one_column(self):
        content = "第一行\n第二行\n"
        report = run_file_diff.created_report("out/report.md", content)
        view = self.diff_view(report, content)
        values = self.texts(view)
        self.assertTrue(any("out/report.md" in v for v in values))
        # "第一行\n第二行\n".split("\n") has three lines, the last empty.
        self.assertIn("+ 3 行", values)
        self.assertIn("− 0 行", values)
        self.assertIn("第一行", values)

    def test_calls_a_created_file_created(self):
        report = run_file_diff.created_report("out/new.md", "内容\n")
        values = self.texts(self.diff_view(report, "内容\n"))
        self.assertTrue(any("本轮新增" in v for v in values))

    def test_says_no_line_changed_when_the_counts_are_zero(self):
        report = run_file_diff.created_report("out/empty.txt", "")
        values = self.texts(self.diff_view(report))
        self.assertTrue(any("没有行变动" in v for v in values))

    def test_says_a_binary_or_oversized_change_cannot_be_shown(self):
        for content, kind in (("\x00\x01", "binary"), ("x" * (run_file_diff.MAX_COUNTED_BYTES + 1), "oversized")):
            with self.subTest(kind=kind):
                report = run_file_diff.created_report("out/a.file", content)
                values = self.texts(self.diff_view(report))
                self.assertTrue(any("无法按行对比" in v for v in values))

    def test_the_heading_counts_come_from_the_report(self):
        content = "一\n二\n三\n"
        report = run_file_diff.created_report("out/a.md", content)
        values = self.texts(self.diff_view(report, content))
        self.assertIn("+ 4 行", values)


if __name__ == "__main__":
    unittest.main(verbosity=2)
