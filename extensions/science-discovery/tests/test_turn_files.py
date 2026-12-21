"""The files a turn's shell executions wrote, for the row under the reply.

Ported from upstream SD desktop ``app/turn-files.ts`` (fdffe03c4); the case
names follow ``tests/turn-files.test.ts``. What the plugin lacks is left out
and said so here: the Runner answer carries no line counts and no
still-exists flag (those come from the server's provenance recorder, which
the plugin does not go through), so there is no B4 / B5 case below.
"""

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from package.plugins.research import turn_files  # noqa: E402

NS = SimpleNamespace


def execution(created=(), modified=()):
    return dict(createdFiles=list(created), modifiedFiles=list(modified))


class TurnFilesTests(unittest.TestCase):
    def test_lists_what_a_run_s_executions_created_and_what_they_changed(self):
        files = turn_files.turn_files([execution(["report.md"], ["data.csv"])], set())
        self.assertEqual([f["path"] for f in files], ["data.csv", "report.md"])
        self.assertEqual({f["path"]: f["change"] for f in files},
                         {"report.md": "created", "data.csv": "modified"})

    def test_marks_a_file_the_run_only_changed_as_modified(self):
        files = turn_files.turn_files([execution([], ["notes.txt"]), execution([], ["notes.txt"])], set())
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0]["change"], "modified")

    def test_leaves_out_the_files_the_run_s_declared_artifacts_stand_for(self):
        files = turn_files.turn_files(
            [execution(["report.md", "figure.png", "src/plot.py"])], {"report.md", "figure.png"})
        self.assertEqual([f["path"] for f in files], ["src/plot.py"])

    def test_lists_the_files_of_a_failed_or_cancelled_execution_too(self):
        # The list is read from what the execution wrote, not from what the
        # model went on to say, so a failed run still names its files.
        files = turn_files.turn_files([dict(execution(["partial.md"]), success=False)], set())
        self.assertEqual([f["path"] for f in files], ["partial.md"])

    def test_leaves_tooling_directories_out_as_the_workspace_listing_does(self):
        files = turn_files.turn_files(
            [execution(["__pycache__/plot.cpython-313.pyc", ".git/config", "node_modules/x/index.js",
                        "src/__pycache__/plot.cpython-313.pyc", "out/result.json"])], set())
        self.assertEqual([f["path"] for f in files], ["out/result.json"])

    def test_treats_dot_slash_and_backslash_paths_as_the_same_file(self):
        files = turn_files.turn_files([execution(["./report.md"]), execution(["report.md"])],
                                      {"src\\plot.py"})
        self.assertEqual([f["path"] for f in files], ["report.md"])
        self.assertEqual(turn_files.normalize("src\\plot.py"), "src/plot.py")
        self.assertEqual(turn_files.normalize("./a/./b/../c"), None)

    def test_keeps_the_created_change_for_a_file_the_run_created_then_edited(self):
        files = turn_files.turn_files([execution(["report.md"]), execution([], ["report.md"])], set())
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0]["change"], "created")

    def test_lists_a_run_s_files_once_per_path_however_many_executions_name_it(self):
        files = turn_files.turn_files([execution(["a.txt"]), execution(["a.txt"]), execution([], ["a.txt"])], set())
        self.assertEqual(len(files), 1)

    def test_draws_nothing_for_a_run_whose_executions_wrote_no_file(self):
        self.assertEqual(turn_files.turn_files([execution()], set()), [])
        self.assertEqual(turn_files.turn_files([], set()), [])

    def test_reads_each_file_s_kind_from_its_name(self):
        kinds = {"plot.py": "script", "data.csv": "dataset", "table.tsv": "dataset", "book.xlsx": "dataset",
                 "fig.png": "figure", "web.html": "html", "out.json": "json", "notes.md": "markdown",
                 "readme.txt": "other", "archive.zip": "other"}
        for path, kind in kinds.items():
            with self.subTest(path=path):
                self.assertEqual(turn_files.file_kind(path), kind)

    def test_an_execution_that_did_not_report_files_names_none(self):
        # An older runner, or the host bash tool, answers without the two keys.
        self.assertEqual(turn_files.turn_files([dict(exitCode=0), {}, None], set()), [])


class TurnFilesRowTests(unittest.IsolatedAsyncioTestCase):
    """The row itself: saved when the turn ends, drawn under the reply before
    the artifact cards, folded after four rows, named only where the reply is
    read-only (upstream turn-files-card.test.tsx)."""

    async def asyncSetUp(self):
        from package.plugins.research import extension
        self.extension = extension
        self.host = extension.Research()
        self.snap = NS(exists=False, version=0)

        async def save(ref, value, expected_version):
            self.assertEqual(self.snap.version, expected_version)
            self.snap.value, self.snap.exists = value, True
            self.snap.version += 1

        self.ops = NS(session_context=NS(session_id="test", metadata={}),
                      state=NS(set=save, get=AsyncMock(return_value=self.snap)),
                      tool=NS(register=AsyncMock()), ui=NS(render=AsyncMock()))
        self.turn = dict(user_query="运行脚本并生成报告", request_id="req", turn="turn",
                         passive=True, ix=0, mode="off")
        self.host.inflight[self.host.sid(self.ops)] = self.turn

    async def finish(self, reason="completed"):
        event = NS(event_input=NS(turn_id="turn", reason=reason, answer="已完成。"))
        with patch.object(self.host, "repaint", AsyncMock()) as repaint:
            await self.host.complete(event, self.ops, AsyncMock(return_value="host"))
        return repaint

    def rows(self, state, request="req"):
        """Every Text value the turn-files card of a reply draws, in order."""
        tree = self.extension.reply_view(state, request)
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

    async def test_waits_for_the_run_to_end_before_it_lists_anything(self):
        self.turn["executions"] = [execution(["report.md"])]
        # Nothing is saved while the turn is still running: the row is built
        # from the whole turn, so it waits for the end like upstream does.
        self.assertNotIn("turn_files", self.snap.value if self.snap.exists else {})
        await self.finish()
        self.assertEqual(self.snap.value["turn_files"]["req"][0]["path"], "report.md")

    async def test_names_a_single_file_in_one_row_with_what_it_is(self):
        self.turn["executions"] = [execution(["report.md"])]
        await self.finish()
        texts = self.rows(self.snap.value)
        self.assertTrue(any("report.md" in t for t in texts), texts)
        self.assertIn("文档", texts)
        self.assertIn("新增", texts)
        self.assertFalse(any("个文件" in t for t in texts), texts)

    async def test_heads_several_files_with_the_count_and_gives_each_one_a_row(self):
        self.turn["executions"] = [execution(["a.py", "b.py"], ["c.csv"])]
        await self.finish()
        texts = self.rows(self.snap.value)
        self.assertTrue(any("已编辑 3 个文件" in t and "新增 2" in t and "修改 1" in t for t in texts), texts)
        for path in ("a.py", "b.py", "c.csv"):
            self.assertTrue(any(path in t for t in texts), (path, texts))

    async def test_shows_four_rows_and_folds_the_rest_behind_an_expander(self):
        self.turn["executions"] = [execution([f"f{i}.txt" for i in range(6)])]
        await self.finish()
        tree = self.extension.reply_view(self.snap.value, "req")
        buttons = [n for n in self.walk(tree) if getattr(n, "component", None) == "Button"]
        self.assertTrue(any("展开" in (n.props.get("value") or "") for n in buttons), buttons)
        self.assertEqual(sum(1 for t in self.rows(self.snap.value) if t.startswith("f")), 4)
        self.snap.value["turn_files_expanded"] = ["req"]
        self.assertEqual(sum(1 for t in self.rows(self.snap.value) if t.startswith("f")), 6)

    async def test_leaves_out_files_an_artifact_card_already_shows(self):
        self.turn["executions"] = [execution(["report.md", "plot.py"])]
        self.turn["delivered"] = ["report.md"]
        with patch.object(self.extension.output_files, "save_deliveries", AsyncMock(return_value=[])), \
                patch.object(self.extension.output_files, "remember", AsyncMock(return_value=False)):
            await self.finish()
        paths = [f["path"] for f in self.snap.value["turn_files"]["req"]]
        self.assertEqual(paths, ["plot.py"])

    async def test_a_stopped_turn_lists_the_workspace_not_only_what_it_wrote(self):
        # Upstream: a stopped run lists the workspace, so a file an earlier
        # run wrote is listed next to the one this run got to.
        self.turn["executions"] = [execution(["partial.md"])]
        self.ops.session = NS(files=AsyncMock(return_value=dict(status="ready", treeData=[
            dict(kind="file", path="partial.md"), dict(kind="file", path="old.md")])) )
        await self.finish(reason="cancelled")
        self.assertEqual([f["path"] for f in self.snap.value["turn_files"]["req"]], ["old.md", "partial.md"])

    async def test_a_turn_that_wrote_nothing_draws_no_row(self):
        state = self.extension.unpack(NS(exists=False))
        state.update(mode="off")
        await self.ops.state.set(None, state, expected_version=self.snap.version)
        await self.finish()
        self.assertNotIn("turn_files", self.snap.value)

    async def test_a_stopped_turn_lists_the_whole_workspace(self):
        # Upstream AssistantTurn.tsx:512-526: when the reader stopped the run,
        # the card lists the workspace (not "what this run wrote"), and the
        # heading says so.
        self.turn.pop("executions", None)
        self.ops.session = NS(files=AsyncMock(return_value=dict(status="ready", treeData=[
            dict(kind="file", path="report.md"), dict(kind="directory", path="src", children=[
                dict(kind="file", path="src/plot.py")])])))
        await self.finish(reason="cancelled")
        texts = self.rows(self.snap.value)
        self.assertIn("本轮已取消；工作区中有 2 个文件。", texts)
        self.assertTrue(any("report.md" in t for t in texts) and any("src/plot.py" in t for t in texts), texts)

    async def test_a_listing_that_reached_the_scan_bound_says_at_least(self):
        # Upstream WORKSPACE_LISTING_BOUND: a listing that hit the bound is a
        # floor. The host's own bound is 512 tree nodes; the plugin reads the
        # host's "truncated" flag rather than counting.
        self.turn.pop("executions", None)
        self.ops.session = NS(files=AsyncMock(return_value=dict(
            status="ready", truncated=True, treeData=[dict(kind="file", path="a.txt")])))
        await self.finish(reason="cancelled")
        self.assertIn("本轮已取消；工作区中至少有 1 个文件。", self.rows(self.snap.value))

    async def test_a_stopped_turn_offers_publish_and_reports_how_it_went(self):
        self.turn.pop("executions", None)
        self.ops.session = NS(
            files=AsyncMock(return_value=dict(status="ready", treeData=[dict(kind="file", path="report.md")])),
            read_file=AsyncMock(return_value=dict(status="ready", file=dict(path="report.md", content="正文", mimeType="text/markdown"))))
        await self.finish(reason="cancelled")
        state = self.snap.value
        buttons = [n for n in self.walk(self.extension.reply_view(state, "req"))
                   if getattr(n, "component", None) == "Button"]
        self.assertTrue(any((n.props.get("value") or "") == "发布为产物" for n in buttons), buttons)
        event = NS(event_input=NS(target=NS(session_id="test", slot_id=self.extension.AFTER,
                                            instance_key="req", package_id=self.extension.PKG),
                                  payload=dict(action_id="publish_report.md")))
        await self.host.handle(event, self.ops, AsyncMock(return_value=NS(accepted=True)))
        state = self.snap.value
        self.assertEqual(state["turn_files_published"]["req"]["report.md"], "published")
        v = state["versions"][-1]
        self.assertEqual((v["file"], v["origin"]), ("report.md", "user_published"))
        self.assertNotIn("发布为产物", [n.props.get("value") for n in self.walk(self.extension.reply_view(state, "req"))
                                         if getattr(n, "component", None) == "Button"])
        self.assertIn("已发布", self.rows(state, "req"))

    async def test_a_file_the_host_cannot_read_fails_to_publish_and_can_be_retried(self):
        self.turn.pop("executions", None)
        self.ops.session = NS(
            files=AsyncMock(return_value=dict(status="ready", treeData=[dict(kind="file", path="big.png")])),
            read_file=AsyncMock(return_value=dict(status="missing", file=None)))
        await self.finish(reason="cancelled")
        event = NS(event_input=NS(target=NS(session_id="test", slot_id=self.extension.AFTER,
                                            instance_key="req", package_id=self.extension.PKG),
                                  payload=dict(action_id="publish_big.png")))
        await self.host.handle(event, self.ops, AsyncMock(return_value=NS(accepted=True)))
        self.assertEqual(self.snap.value["turn_files_published"]["req"]["big.png"], "failed")
        buttons = [n.props.get("value") for n in self.walk(self.extension.reply_view(self.snap.value, "req"))
                   if getattr(n, "component", None) == "Button"]
        self.assertTrue(buttons and any("重试" in (b or "") for b in buttons), buttons)

    def walk(self, tree):
        stack, out = [tree], []
        while stack:
            node = stack.pop(0)
            out.append(node)
            stack.extend(getattr(node, "children", None) or ())
        return out


if __name__ == "__main__":
    unittest.main()
