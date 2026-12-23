"""Subagent tools must pass the research-mode tool gate (G-Subagent技能编排 组 4).

The plugin registers sd-<role> subagent types (组 2) and teaches the composed
prompt to dispatch them (组 3). If the extension's ALLOWED gate omits the host
subagent tools, every subagent_spawn call is denied with DENIED, so the
registered roles can never actually be dispatched. Real-machine acceptance on
2026-12-23 caught exactly this: the host executed the deny branch. The six host
tool names come from build_subagent_tools (jiuwenswarm subagent_tools.py).
"""
import unittest

from package.plugins.research import extension

HOST_SUBAGENT_TOOLS = (
    "subagent_spawn",
    "subagent_wait",
    "subagent_list",
    "subagent_send_input",
    "subagent_close",
    "subagent_resume",
)


class SubagentGateTests(unittest.TestCase):
    def test_host_subagent_tools_allowed(self):
        for name in HOST_SUBAGENT_TOOLS:
            self.assertIn(
                name, extension.ALLOWED,
                f"科研模式工具门控拒绝宿主子代理工具 {name}："
                "注册了 sd-<role> 角色却无法派发（真机验收 2026-12-23 实测 DENIED）。",
            )

    def test_deny_list_unchanged_for_paid_search(self):
        # 门控放宽只针对宿主子代理六卡；付费搜索仍被拒。
        self.assertNotIn("paid_search", extension.ALLOWED)


if __name__ == "__main__":
    unittest.main()
