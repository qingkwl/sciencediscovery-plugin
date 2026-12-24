"""UI slot routing and reader drawing cleanup across sessions."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from jiuwenswarm.extensions_v2.webui.schema import validate_root
from package.plugins.research import extension as ui


class ReaderRelease(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.plugin = ui.Research()
        self.target = ui.RenderTarget("session", ui.PANEL, ui.PKG, "reader")
        self.key = ("viewer", self.target.key)
        self.state = ui.unpack(SimpleNamespace(exists=False))
        self.state["branches"].append(dict(name="second"))
        self.ops = SimpleNamespace(
            session_context=SimpleNamespace(session_id="session", metadata={"user_id": "viewer"}),
            ui=SimpleNamespace(render=AsyncMock(), release_resources=AsyncMock()),
        )
        self.get = self.enterContext(patch.object(
            ui.recovery, "get", AsyncMock(return_value=SimpleNamespace(exists=True, value=self.state))
        ))
        self.report = self.enterContext(patch.object(ui.setup_sd, "report", return_value={}))

    def published(self):
        self.plugin.drawings[self.key] = ("fingerprint", "https://host/old", "resource-old")

    async def render(self, status="delivered"):
        event = SimpleNamespace(event_type="ui.render", event_input=ui.UiRenderInput(self.target))
        nxt = AsyncMock(return_value=SimpleNamespace(status=status, accepted=True))
        result = await self.plugin.render(event, self.ops, nxt)
        return result, nxt

    def assertReleased(self):
        self.assertNotIn(self.key, self.plugin.drawings)
        self.ops.ui.release_resources.assert_awaited_once_with("resource-old")

    async def test_unavailable_file_releases_old_drawing(self):
        self.state["reader"] = {"unavailable": True}
        self.published()
        result, nxt = await self.render()
        self.assertEqual(result.status, "delivered")
        self.assertTrue(validate_root(nxt.await_args.args[0].event_input.root).ok)
        self.assertReleased()

    async def test_unreadable_output_releases_old_drawing(self):
        self.state["reader"] = {"output": "result.txt"}
        resolve = self.enterContext(patch.object(
            ui.output_files, "resolve", AsyncMock(return_value=(None, "missing"))
        ))
        self.published()
        await self.render()
        self.assertEqual(resolve.await_count, 1)
        self.assertReleased()

    async def test_graph_error_releases_old_drawing(self):
        self.state["reader"] = "@memory"
        self.enterContext(patch.object(
            ui.runtime_client, "one", AsyncMock(side_effect=RuntimeError("down"))
        ))
        self.published()
        await self.render()
        self.assertReleased()

    async def test_missing_selection_releases_old_drawing(self):
        self.state["reader"] = None
        self.published()
        await self.render()
        self.assertReleased()

    async def test_disabled_graph_releases_old_drawing(self):
        self.state["reader"] = "@memory"
        self.state["disabled"] = True
        self.published()
        await self.render()
        self.assertReleased()

    async def test_undelivered_frame_keeps_old_drawing(self):
        self.state["reader"] = None
        self.published()
        result, _ = await self.render(status="rejected")
        self.assertEqual(result.status, "rejected")
        self.assertIn(self.key, self.plugin.drawings)
        self.ops.ui.release_resources.assert_not_awaited()


class SessionCleanup(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.plugin = ui.Research()
        self.ops = SimpleNamespace(
            session_context=SimpleNamespace(session_id="session", metadata={}),
            ui=SimpleNamespace(release_resources=AsyncMock()),
        )

    def draw(self, session, instance="reader", user="viewer", resource="r1"):
        target = ui.RenderTarget(session, ui.PANEL, ui.PKG, instance)
        key = (user, target.key)
        self.plugin.drawings[key] = ("fp", "https://host/" + resource, resource)
        return key

    async def test_session_end_releases_only_its_drawings(self):
        mine = self.draw("session", resource="r1")
        mine_notebook = self.draw("session", instance="notebook", resource="r2")
        other = self.draw("other", resource="r3")
        prefix = self.draw("session2", resource="r4")
        nxt = AsyncMock(return_value="receipt")
        result = await self.plugin.closed(SimpleNamespace(), self.ops, nxt)
        self.assertEqual(result, "receipt")
        self.assertEqual(set(self.plugin.drawings), {other, prefix})
        self.assertEqual(
            {call.args[0] for call in self.ops.ui.release_resources.await_args_list},
            {"r1", "r2"},
        )
        self.assertNotIn(mine, self.plugin.drawings)
        self.assertNotIn(mine_notebook, self.plugin.drawings)
        nxt.assert_awaited_once()

    async def test_release_failure_keeps_core_receipt(self):
        key = self.draw("session", resource="r1")
        self.ops.ui.release_resources.side_effect = PermissionError("closed")
        nxt = AsyncMock(return_value="receipt")
        result = await self.plugin.closed(SimpleNamespace(), self.ops, nxt)
        self.assertEqual(result, "receipt")
        self.assertNotIn(key, self.plugin.drawings)

    async def test_register_subscribes_session_end(self):
        handlers = []

        class Registrar:
            def register_event_handler(self, name, handler, pattern):
                handlers.append((name, handler.__name__))

        self.plugin.register(Registrar())
        self.assertIn(("session.end", "closed"), handlers)


class ReadyRouting(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.plugin = ui.Research()
        self.ops = SimpleNamespace(
            session_context=SimpleNamespace(session_id="session", metadata={"user_id": "viewer"}),
            ui=SimpleNamespace(render=AsyncMock(), release_resources=AsyncMock()),
        )

    async def ready(self, target):
        event = SimpleNamespace(event_input=SimpleNamespace(target=target))
        nxt = AsyncMock(return_value="receipt")
        result = await self.plugin.ready(event, self.ops, nxt)
        return result, nxt

    async def test_reader_ready_renders_reader_only(self):
        target = ui.RenderTarget("session", ui.PANEL, ui.PKG, "reader")
        result, nxt = await self.ready(target)
        self.assertEqual(result, "receipt")
        self.ops.ui.render.assert_awaited_once_with(ui.UiRenderInput(target))
        nxt.assert_awaited_once()

    async def test_empty_panel_ready_renders_reader_and_notebook(self):
        # The host sends one slot-level ready (empty instance_key) per slot; it must
        # produce both right-panel contributions so the reader tab is discoverable.
        target = ui.RenderTarget("session", ui.PANEL, ui.PKG, "")
        result, nxt = await self.ready(target)
        self.assertEqual(result, "receipt")
        self.assertEqual(
            [call.args[0] for call in self.ops.ui.render.await_args_list],
            [
                ui.UiRenderInput(ui.RenderTarget("session", ui.PANEL, ui.PKG, "reader")),
                ui.UiRenderInput(ui.RenderTarget("session", ui.PANEL, ui.PKG, "notebook")),
            ],
        )
        nxt.assert_awaited_once()

    async def test_notebook_ready_renders_notebook(self):
        target = ui.RenderTarget("session", ui.PANEL, ui.PKG, "notebook")
        await self.ready(target)
        self.ops.ui.render.assert_awaited_once_with(ui.UiRenderInput(target))

    async def test_mode_ready_renders_mode(self):
        target = ui.RenderTarget("session", ui.BAR, ui.PKG, "")
        await self.ready(target)
        self.ops.ui.render.assert_awaited_once_with(
            ui.UiRenderInput(ui.RenderTarget("session", ui.BAR, ui.PKG, "mode"))
        )

    async def test_unknown_instance_key_is_not_rendered(self):
        target = ui.RenderTarget("session", ui.PANEL, ui.PKG, "other")
        result, nxt = await self.ready(target)
        self.assertEqual(result, "receipt")
        self.ops.ui.render.assert_not_awaited()
        nxt.assert_awaited_once()

    async def test_other_package_is_ignored(self):
        target = ui.RenderTarget("session", ui.PANEL, "other.package", "notebook")
        result, _ = await self.ready(target)
        self.assertEqual(result, "receipt")
        self.ops.ui.render.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
