"""Global research defaults: application-scope storage plus session override.

对齐原版 SD 两层设置语义（store.ts:3849-3853 resolveIdeaTreeSettings：
会话 override 逐字段覆盖全局默认；保存后对之后启动的研究生效）。
"""
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from package.plugins.research import ideas, conversation
from package.plugins.research import extension as ui


def make_ops(user="u1", session="s1"):
    return SimpleNamespace(
        session_context=SimpleNamespace(
            metadata={"user_id": user}, session_id=session
        )
    )


class Defaults(unittest.TestCase):
    def setUp(self):
        self.ops = make_ops()

    def test_defaults_ref_is_account_scoped_and_session_independent(self):
        from package.plugins.research import extension as ui

        ref = ui.defaults_setting(self.ops)
        self.assertEqual(ref.scope, "application")
        self.assertTrue(ref.key.startswith("study_"))
        other = make_ops(user="u1", session="s2")
        self.assertEqual(ref.key, ui.defaults_setting(other).key)
        stranger = make_ops(user="u2", session="s1")
        self.assertNotEqual(ref.key, ui.defaults_setting(stranger).key)

    def test_merged_config_falls_back_to_saved_defaults(self):
        from package.plugins.research import extension as ui

        saved = ui.default_values({"depth": 3, "template": "水处理材料"})
        cfg = ideas.config({}, saved)
        self.assertEqual(cfg["depth"], 3)
        self.assertEqual(cfg["template"], "水处理材料")
        # 未保存的字段回落插件内置默认
        self.assertEqual(cfg["budget"], 12)
        self.assertEqual(cfg["width"], 3)
        self.assertEqual(cfg["direction"], "maximize")

    def test_session_values_override_saved_defaults(self):
        from package.plugins.research import extension as ui

        saved = ui.default_values({"depth": 3})
        state = {"depth": 5}
        cfg = ideas.config(state, saved)
        self.assertEqual(cfg["depth"], 5)

    def test_saved_defaults_reach_study_settings(self):
        from package.plugins.research import extension as ui

        saved = ui.default_values({"depth": 3, "budget": 20, "width": 1})
        state = dict(mode="tree", active=0, width=2,
                     branches=[dict(name="比较均值。", notes=[], objective="比较均值。")])
        # 会话未设置 depth/budget：回落全局默认；width 显式=2 覆盖默认 1
        plan = ideas.plan(state)
        record = ideas.start(dict(plan, config=ideas.config(state, saved)), "test")
        self.assertEqual(record["settings"]["maxDepth"], 3)
        self.assertEqual(record["settings"]["maxNodes"], 20)
        # width=2（标准）覆盖默认 1（快速）
        self.assertEqual(record["settings"]["explorationIntensity"], "standard")

    def test_save_and_read_roundtrip(self):
        from package.plugins.research import extension as ui

        saved = ui.save_defaults({"template": "水处理材料", "depth": 8})
        self.assertEqual(saved, {"template": "水处理材料", "depth": 8})
        # 未知字段与非法值被拒收，返回 None 表示保存失败
        self.assertIsNone(ui.save_defaults({"depth": 99}))
        self.assertIsNone(ui.save_defaults({"template": "未知模板"}))

    def test_params_command_still_session_only(self):
        state = dict(mode="tree", active=0, width=1, budget=20, depth=3,
                     branches=[dict(name="主问题", notes=[])])
        reply, kind = conversation.prepare(state, "研究参数：深度 7", [])
        self.assertEqual(kind, "local")
        self.assertIn("深度 7", str(reply))
        # 会话值进状态；全局默认不参与口令路径
        self.assertEqual(state["depth"], 7)

    def test_frozen_study_not_affected_by_defaults(self):
        from package.plugins.research import extension as ui

        saved = ui.default_values({"depth": 3})
        state = dict(mode="tree", active=0,
                     branches=[dict(name="比较均值。", notes=[], objective="比较均值。")])
        plan = ideas.plan(state)
        record = ideas.start(dict(plan, config=ideas.config(state, saved)), "test")
        # 研究冻结后再改全局默认：settings 快照不变
        saved2 = ui.default_values({"depth": 20})
        self.assertEqual(record["settings"]["maxDepth"], 3)
        cfg2 = ideas.config({"depth": 7}, saved2)
        self.assertEqual(cfg2["depth"], 7)  # 会话显式值仍优先
        self.assertEqual(cfg2["budget"], 12)  # 未保存字段回落内置默认


class AttachDefaults(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ops = make_ops(user="U", session="A")
        self.state = dict(mode="tree", active=0, width=1, budget=20, depth=3,
                          branches=[dict(name="比较均值。", notes=[])])
        self.saved = SimpleNamespace(
            exists=True, version=2, value={"depth": 8, "budget": 20, "junk": "x"}
        )
        self.empty = SimpleNamespace(exists=False, version=0, value=None)

    async def test_mirror_uses_state_key_and_sanitizes(self):
        plugin = ui.Research()
        state = deepcopy(self.state)
        with patch.object(ui.recovery, "get", AsyncMock(return_value=self.saved)):
            await plugin.attach_defaults(self.ops, state)
        # 只保留合法字段，未知字段被清掉；state 键承载镜像
        self.assertEqual(state["idea_defaults"], {"depth": 8, "budget": 20})
        with patch.object(ui.recovery, "get", AsyncMock(return_value=self.empty)):
            await plugin.attach_defaults(self.ops, state)
        self.assertEqual(state["idea_defaults"], {})

    async def test_mirror_feeds_config_merge(self):
        plugin = ui.Research()
        # depth 从未设置：回落全局默认 8；width/budget 是会话显式值
        state = dict(mode="tree", active=0, width=1, budget=20,
                     branches=[dict(name="比较均值。", notes=[])])
        with patch.object(ui.recovery, "get", AsyncMock(return_value=self.saved)):
            await plugin.attach_defaults(self.ops, state)
        cfg = ideas.config(state)
        self.assertEqual(cfg["depth"], 8)  # 全局默认
        self.assertEqual(cfg["width"], 1)  # 会话显式值优先
        self.assertEqual(cfg["budget"], 20)  # 会话值优先于默认
        self.assertEqual(cfg["template"], "通用科学假设")  # 未保存字段回落内置默认

    async def test_save_action_persists_application_state(self):
        plugin = ui.Research()
        snapshot = SimpleNamespace(exists=True, version=5, value=deepcopy(self.state))
        calls = {}

        async def fake_put(ops, ref, value, *, expected_version):
            calls[ref.key] = (deepcopy(value), expected_version, ref.scope)
            return SimpleNamespace(is_set=True)

        event = SimpleNamespace(
            event_input=SimpleNamespace(
                target=SimpleNamespace(
                    slot_id=ui.PANEL, instance_key="notebook",
                    session_id="A", package_id=ui.PKG,
                ),
                payload={"action_id": "it_default_save"},
            ),
            event_type="ui.action",
        )
        state_snap = SimpleNamespace(exists=True, version=5, value=deepcopy(self.state))
        pref = SimpleNamespace(exists=False, version=0, value=None)

        # recovery.get 按 ref 分流：STATE 命中会话快照；defaults ref 命中空 pref
        async def get_by_ref(ops, ref):
            if ref.scope == "application":
                return pref
            return state_snap

        with patch.object(ui.recovery, "get", AsyncMock(side_effect=get_by_ref)), \
             patch.object(ui.recovery, "put", AsyncMock(side_effect=fake_put)), \
             patch.object(plugin, "chat_refresh", AsyncMock()):
            await plugin.handle(event, self.ops, AsyncMock(return_value=SimpleNamespace(accepted=True)))

        ref = ui.defaults_setting(self.ops)
        self.assertIn(ref.key, calls)  # 保存写进应用作用域
        value, expected, scope = calls[ref.key]
        self.assertEqual(scope, "application")
        self.assertEqual(expected, 0)  # 以 get 到的版本为基线
        self.assertEqual(value["depth"], 3)  # 当前会话参数成为全局默认
        self.assertEqual(value["width"], 1)
        self.assertEqual(value["budget"], 20)
        self.assertNotIn("junk", value)


if __name__ == "__main__":
    unittest.main()
