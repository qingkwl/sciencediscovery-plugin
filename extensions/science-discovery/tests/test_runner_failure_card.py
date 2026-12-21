import sys
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from package.plugins.research import extension


def walk(node):
    """Flatten a Node tree: yield (component, props, events)."""
    if isinstance(node, extension.Node):
        yield node
        for child in node.children or ():
            yield from walk(child)


def strings(node):
    for n in walk(node):
        if n.component == "Text":
            yield n.props.get("value", "")
        elif n.component == "Tag":
            yield n.props.get("children", "")


class RunnerFailureViewTests(unittest.TestCase):
    def test_titles_map_runner_codes(self):
        from package.plugins.research import runner_failures
        self.assertEqual(runner_failures.TITLES["RUNNER_UNAVAILABLE"], "隔离环境不可用")
        self.assertEqual(runner_failures.TITLES["RUNNER_BINDING_CHANGED"], "绑定已变化")
        self.assertEqual(runner_failures.TITLES["RUNNER_STOPPED"], "执行已停止")
        self.assertEqual(runner_failures.TITLES["RUNNER_RESULT_UNKNOWN"], "结果未知")
        self.assertEqual(runner_failures.TITLES["RUNNER_NOT_BOUND"], "目标不匹配")
        self.assertEqual(runner_failures.TITLES["RUNNER_BINDING_INVALID"], "绑定失效")
        self.assertEqual(runner_failures.TITLES["RUNNER_INVALID_CAPABILITY"], "能力不符")
        # Fallback mirrors run-failure.ts formatRunFailureTitle: unknown codes
        # fall back to the generic title, never a raw token in the heading.
        self.assertEqual(runner_failures.title_for("RUNNER_NOPE"), "运行失败")

    def test_every_code_has_advice_sentence(self):
        from package.plugins.research import runner_failures
        for code in runner_failures.TITLES:
            advice = runner_failures.advice_for(code, "reason-x")
            self.assertTrue(advice)
            self.assertNotIn("RUNNER_", advice)

    def test_view_structure_matches_original_card(self):
        from package.plugins.research import runner_failures
        failures = [
            dict(code="RUNNER_UNAVAILABLE", reason="dependency-unavailable",
                 runnerId="a" * 32, message="RUNNER_UNAVAILABLE dependency-unavailable"),
        ]
        root = runner_failures.view(failures)
        flat = list(walk(root))
        texts = list(strings(root))
        self.assertIn("隔离环境不可用", texts)
        self.assertIn("技术详情", texts)
        self.assertIn("失败码 RUNNER_UNAVAILABLE", texts)
        # Advice mentions the underlying reason translated, not the raw token.
        self.assertTrue(any("依赖" in t or "不可用" in t for t in texts))
        # No retry control: the plugin cannot re-send the user message, and the
        # original keeps the control absent when the surface has no resend path.
        buttons = [n for n in flat if n.component == "Button"]
        self.assertEqual(buttons, [])
        # Collapsed technical details keep the raw message for the record.
        self.assertIn("RUNNER_UNAVAILABLE dependency-unavailable", texts)

    def test_view_empty_is_none(self):
        from package.plugins.research import runner_failures
        self.assertIsNone(runner_failures.view([]))
        self.assertIsNone(runner_failures.view(None))

    def test_view_groups_repeated_codes(self):
        from package.plugins.research import runner_failures
        failures = [
            dict(code="RUNNER_UNAVAILABLE", reason="shell-unavailable",
                 runnerId="a" * 32, message="RUNNER_UNAVAILABLE shell-unavailable"),
            dict(code="RUNNER_UNAVAILABLE", reason="shell-unavailable",
                 runnerId="a" * 32, message="RUNNER_UNAVAILABLE shell-unavailable"),
        ]
        root = runner_failures.view(failures)
        texts = list(strings(root))
        # One card, two occurrences: the heading is not duplicated.
        self.assertEqual(texts.count("隔离环境不可用"), 1)
        self.assertTrue(any("2 次" in t for t in texts))


if __name__ == "__main__":
    unittest.main()
