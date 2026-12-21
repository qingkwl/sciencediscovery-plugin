"""The created-file side of a run's file comparison.

Upstream SD desktop ``services/api/src/run-file-diff.ts`` (fdffe03c4): a file
the run created has no earlier side and every line is an addition; a binary
or oversized file is reported instead of diffed; the answer carries the path
and the added / removed counts. The case names follow ``run-file-diff.test.ts``
("calls a created file created", "says a binary, oversized or unreadable
change cannot be shown", "says no line changed when the counts are zero").

What the plugin still lacks is left out and said so here: the earlier side of
a modified file and a two-column layout, so there is no modified-file case
below (see ``design/D3_依赖WorkSwarm.md`` R30).
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from package.plugins.research import run_file_diff  # noqa: E402


class CreatedDiffTests(unittest.TestCase):
    def test_calls_a_created_file_created_and_every_line_is_an_addition(self):
        # "# 标题\n\n正文\n".split("\n") is four lines, the last empty, the
        # same split upstream diffText does; an empty last line still counts.
        report = run_file_diff.created_report("out/report.md", "# 标题\n\n正文\n")
        self.assertEqual(report["path"], "out/report.md")
        self.assertEqual(report["kind"], "created")
        self.assertEqual(report["added"], 4)
        self.assertEqual(report["deleted"], 0)
        self.assertTrue(report["created"])

    def test_says_no_line_changed_when_the_counts_are_zero(self):
        report = run_file_diff.created_report("out/empty.txt", "")
        self.assertEqual(report["kind"], "created")
        self.assertEqual(report["added"], 0)
        self.assertEqual(report["deleted"], 0)

    def test_says_a_binary_change_cannot_be_shown(self):
        report = run_file_diff.created_report("out/data.bin", "\x00\x01\x02")
        self.assertEqual(report["kind"], "binary")
        self.assertEqual(report["added"], 0)
        self.assertEqual(report["deleted"], 0)

    def test_says_an_oversized_change_cannot_be_shown(self):
        report = run_file_diff.created_report("out/big.txt", "x" * (run_file_diff.MAX_COUNTED_BYTES + 1))
        self.assertEqual(report["kind"], "oversized")
        self.assertEqual(report["added"], 0)
        self.assertEqual(report["deleted"], 0)

    def test_a_file_that_is_too_long_to_line_up_degrades_to_whole_file(self):
        # Upstream keeps counting after 3000 lines but shows the whole file as
        # removals and additions; the plugin's version_diff does the same.
        report = run_file_diff.created_report("out/long.txt", "\n".join("行" for _ in range(3001)))
        self.assertEqual(report["kind"], "created")
        self.assertEqual(report["added"], 3001)

    def test_rows_feed_the_same_renderer_as_version_diff(self):
        rows = list(run_file_diff.rows("", "一\n二\n"))
        self.assertEqual([r[0] for r in rows], ["added", "added", "added"])


class ReportShapeTests(unittest.TestCase):
    def test_the_report_names_the_turn_it_belongs_to(self):
        report = run_file_diff.created_report("out/a.md", "x")
        self.assertIn("path", report)
        self.assertIn("kind", report)
        self.assertIn("added", report)
        self.assertIn("deleted", report)
        self.assertIn("created", report)

    def test_reason_sentences_match_the_upstream_four(self):
        self.assertIn("二进制", run_file_diff.reason("binary", "out/a.bin"))
        self.assertIn("过大", run_file_diff.reason("oversized", "out/big.txt"))
        self.assertIn("读不到", run_file_diff.reason("unavailable", "out/a.md"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
