"""The turn-diff action: the turn-files row's comparison button for a file
the run created (upstream app/turn-files-card.tsx opens FileDiffView).

Clicking the comparison on a created file reads the file through the host,
computes the report once, saves it on the reader state and renders the
reader panel; a file the run only modified offers no comparison (its
earlier side is the host's to give, R30); a file that cannot be read says
so instead of showing an empty comparison.
"""

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

NS = SimpleNamespace


class TurnDiffActionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from package.plugins.research import extension
        self.extension = extension
        self.host = extension.Research()
        self.snap = NS(exists=False, version=0)

        async def save(ref, value, expected_version):
            self.assertEqual(self.snap.version, expected_version)
            self.snap.value, self.snap.exists = value, True
            self.snap.version += 1

        self.state = dict(
            mode="off", branches=[dict(name="分支", notes=[], research=None, run={})],
            active=0, versions=[], turn_files={"req": [
                dict(path="out/report.md", change="created", kind="markdown"),
                dict(path="out/notes.txt", change="modified", kind="other"),
            ]},
        )
        self.snap.value, self.snap.exists = self.state, True
        self.snap.version = 1
        self.ops = NS(session_context=NS(session_id="s1", metadata={}),
                      state=NS(set=save, get=AsyncMock(return_value=self.snap)),
                      tool=NS(register=AsyncMock()), ui=NS(render=AsyncMock()))
        self.reader = None
        self.rendered = []

        async def render(inp):
            self.rendered.append(inp)

        self.ops.ui = NS(render=render)

    def event(self, key):
        target = NS(session_id="s1", slot_id=self.extension.AFTER,
                    instance_key="req", package_id=self.extension.PKG)
        return NS(event_type="ui.action",
                  event_input=NS(target=target, payload=dict(action_id=key)))

    async def run_action(self, key):
        event = self.event(key)
        await self.host.handle(event, self.ops, AsyncMock(return_value=NS(accepted=True)))

    def turn_files_rows(self):
        tree = self.extension.reply_view(self.snap.value, "req")
        found = []
        stack = [tree]
        while stack:
            node = stack.pop(0)
            children = getattr(node, "children", None) or ()
            props = getattr(node, "props", None) or {}
            if getattr(node, "component", None) == "Button" and props.get("value"):
                found.append(props["value"])
            stack.extend(children)
        return found

    async def test_the_row_offers_a_comparison_only_for_created_files(self):
        rows = self.turn_files_rows()
        self.assertIn("对比", rows)
        self.assertEqual(rows.count("对比"), 1, "only the created file gets a comparison")

    async def test_clicking_the_comparison_saves_the_report_and_renders_the_reader(self):
        content = "# 报告\n\n正文。\n"
        self.ops.session = NS(
            read_file=AsyncMock(return_value=dict(status="ready",
                                                  file=dict(path="out/report.md", content=content))))
        await self.run_action("turn_diff_out/report.md")
        reader = self.snap.value["reader"]
        self.assertEqual(reader["diff"]["path"], "out/report.md")
        self.assertEqual(reader["diff"]["kind"], "created")
        self.assertEqual(reader["diff"]["added"], 4)
        self.assertEqual(reader["text"], content)
        self.assertTrue(self.rendered, "the reader panel was rendered")

    async def test_a_file_that_cannot_be_read_says_unavailable(self):
        self.ops.session = NS(read_file=AsyncMock(return_value=dict(status="missing", file=None)))
        await self.run_action("turn_diff_out/report.md")
        reader = self.snap.value["reader"]
        self.assertEqual(reader["diff"]["kind"], "unavailable")
        self.assertEqual(reader["diff"]["path"], "out/report.md")

    async def test_a_modified_file_s_comparison_does_nothing(self):
        self.ops.session = NS(read_file=AsyncMock(return_value=dict(status="ready", file=dict(content="x"))))
        await self.run_action("turn_diff_out/notes.txt")
        self.assertNotIn("reader", self.snap.value)
        self.assertFalse(self.rendered)


if __name__ == "__main__":
    unittest.main(verbosity=2)
