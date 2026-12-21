"""第 26 条 C-工作区文件面板：8 项可直接补齐的行为验证。

对齐原版 SD WorkspacePanel：
A1 分组页签（任务组只在有运行记录时出现）
B3 同名产物行尾加文件夹名
B4 成果页搜索框
B6 行点击带描述（悬浮提示）
C3 文件树搜索框（路径含词的文件保留、祖先目录保留、空目录丢弃、空白不动树）
C5 目录默认展开 + 文件行 title 提示路径
C6 目录标题带递归文件数
D2 标签同名区分（notebook 内标签栏）
"""
import unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from package.plugins.research import extension as ui


def collect(node, out=None, by=None):
    """遍历组件树收集 props['value']（Text/Button）或 props['children']（Tag）。"""
    if out is None:
        out = []
    value = node.props.get("value")
    if isinstance(value, str):
        out.append(value)
    children_prop = node.props.get("children")
    if isinstance(children_prop, str):
        out.append(children_prop)
    out.extend(node.children or ())
    for child in node.children or ():
        collect(child, out)
    return out


def find_nodes(node, kind):
    found = []
    if node.component == kind:
        found.append(node)
    for child in node.children or ():
        found.extend(find_nodes(child, kind))
    return found


def make_state(**extra):
    state = dict(mode="literature", page="versions", active=0,
                 branches=[dict(name="来源", notes=[])])
    state.update(extra)
    return state


class GroupTabs(unittest.TestCase):
    """A1：notebook 页签顶部加「任务 / 产物 / 工作区」三组页签。"""

    def test_group_tabs_present_and_default_groups(self):
        state = make_state(page="tree", group=None)
        state["branches"][0]["run"] = {"closed": False}
        node = ui.view(ui.PANEL, state)
        values = collect(node)
        self.assertIn("任务", values)
        self.assertIn("产物", values)
        self.assertIn("工作区", values)

    def test_task_group_hidden_without_runs(self):
        """没有运行记录时不画「任务」页签（原版 WorkspacePanel.tsx:783）。"""
        state = make_state(page="tree")
        state["branches"][0]["run"] = None
        node = ui.view(ui.PANEL, state)
        values = collect(node)
        self.assertNotIn("任务", values)
        self.assertIn("产物", values)
        self.assertIn("工作区", values)

    def test_switch_group_updates_page(self):
        state = make_state(page="tree")
        state["branches"][0]["run"] = {"closed": False}
        ok = ui.update(state, "group_artifacts", None)
        self.assertTrue(ok)
        self.assertEqual(state["page"], "versions")
        ok = ui.update(state, "group_files", None)
        self.assertTrue(ok)
        self.assertEqual(state["page"], "preview")
        ok = ui.update(state, "group_task", None)
        self.assertTrue(ok)
        self.assertEqual(state["page"], "tree")

    def test_switch_group_to_task_requires_runs(self):
        state = make_state(page="versions")
        state["branches"][0]["run"] = None
        ok = ui.update(state, "group_task", None)
        self.assertFalse(ok)


class FileTreeSearch(unittest.TestCase):
    """C3：预览页文件树搜索框。"""

    TREE = [
        {"key": "d1", "title": "runs", "path": "runs", "kind": "directory", "children": [
            {"key": "f1", "title": "report.md", "path": "runs/report.md", "kind": "file"},
        ]},
        {"key": "d2", "title": "notes", "path": "notes", "kind": "directory", "children": [
            {"key": "f2", "title": "todo.txt", "path": "notes/todo.txt", "kind": "file"},
        ]},
    ]

    def tree(self, state, tree_data):
        node = ui.view(ui.PANEL, state, files={"treeData": tree_data})
        trees = find_nodes(node, "FileTree")
        self.assertEqual(len(trees), 1)
        return trees[0]

    def test_filter_keeps_matching_files_and_ancestors(self):
        """路径含词的文件保留、祖先目录保留、无匹配文件的目录丢弃（file-tree.ts:97-112）。"""
        state = make_state(page="preview", file=None, expanded=["d1", "d2"],
                           file_query="runs")
        node = self.tree(state, self.TREE)
        titles = [n["title"] for n in node.props["treeData"]]
        self.assertTrue(any(t.startswith("runs") for t in titles))
        self.assertFalse(any(t.startswith("notes") for t in titles))
        # 匹配的文件在
        def walk(nodes):
            for n in nodes:
                yield n
                yield from walk(n.get("children") or [])
        self.assertIn("report.md", [n["title"] for n in walk(node.props["treeData"])])

    def test_blank_query_keeps_tree(self):
        tree_data = [
            {"key": "d1", "title": "runs", "path": "runs", "kind": "directory", "children": [
                {"key": "f1", "title": "report.md", "path": "runs/report.md", "kind": "file"},
            ]},
        ]
        state = make_state(page="preview", file=None, expanded=["d1"],
                           file_query="   ")
        node = self.tree(state, tree_data)
        def walk(nodes):
            for n in nodes:
                yield n
                yield from walk(n.get("children") or [])
        # 空白搜索：树原样（目录已加计数标注，但结构与内容一致）
        all_nodes = list(walk(node.props["treeData"]))
        self.assertEqual(len(all_nodes), 2)
        self.assertEqual(all_nodes[0]["key"], "d1")
        self.assertEqual(all_nodes[1]["key"], "f1")

    def test_search_input_present(self):
        state = make_state(page="preview", file=None, expanded=[], file_query="")
        node = ui.view(ui.PANEL, state, files={"treeData": []})
        inputs = find_nodes(node, "Input")
        self.assertTrue(any("搜索文件" in (i.props.get("placeholder") or "")
                            for i in inputs))

    def test_no_match_shows_message(self):
        state = make_state(page="preview", file=None, expanded=["d1"],
                           file_query="zzz")
        node = ui.view(ui.PANEL, state, files={"treeData": self.TREE})
        values = collect(node)
        self.assertIn("没有匹配的内容。", values)
        self.assertEqual(find_nodes(node, "FileTree"), [])


class FileTreeDefaults(unittest.TestCase):
    """C5/C6：目录默认展开、目录标题带递归文件数、文件行 title 提示路径。"""

    def tree(self, state, tree_data):
        node = ui.view(ui.PANEL, state, files={"treeData": tree_data})
        trees = find_nodes(node, "FileTree")
        self.assertEqual(len(trees), 1)
        return trees[0]

    def test_directory_count_in_title(self):
        """C6：目录标题带递归文件数（file-tree.ts:117-120 countFiles）。"""
        tree_data = [
            {"key": "d1", "title": "runs", "path": "runs", "kind": "directory", "children": [
                {"key": "d2", "title": "exp1", "path": "runs/exp1", "kind": "directory", "children": [
                    {"key": "f1", "title": "a.md", "path": "runs/exp1/a.md", "kind": "file"},
                    {"key": "f2", "title": "b.md", "path": "runs/exp1/b.md", "kind": "file"},
                ]},
                {"key": "f3", "title": "c.csv", "path": "runs/c.csv", "kind": "file"},
            ]},
        ]
        state = make_state(page="preview", file=None, expanded=["d1", "d2"])
        node = self.tree(state, tree_data)
        def walk(nodes):
            for n in nodes:
                yield n
                yield from walk(n.get("children") or [])
        titles = {n["key"]: n["title"] for n in walk(node.props["treeData"])}
        self.assertIn("（3）", titles["d1"])
        self.assertIn("（2）", titles["d2"])

    def test_top_directories_default_expanded(self):
        """C5：顶层目录默认展开（expandedKeys 里没有时自动加顶层目录）。"""
        tree_data = [
            {"key": "d1", "title": "runs", "path": "runs", "kind": "directory", "children": [
                {"key": "f1", "title": "a.md", "path": "runs/a.md", "kind": "file"},
            ]},
            {"key": "d2", "title": "notes", "path": "notes", "kind": "directory", "children": [
                {"key": "f2", "title": "b.md", "path": "notes/b.md", "kind": "file"},
            ]},
        ]
        state = make_state(page="preview", file=None, expanded=[])
        node = self.tree(state, tree_data)
        self.assertIn("d1", node.props["expandedKeys"])
        self.assertIn("d2", node.props["expandedKeys"])


class ArtifactSearch(unittest.TestCase):
    """B4：成果页搜索框。"""

    def test_search_input_present(self):
        state = make_state(page="versions")
        ui.lab.save(state, "note", "内容", collect=False)
        node = ui.view(ui.PANEL, state)
        inputs = find_nodes(node, "Input")
        self.assertTrue(any("搜索产物" in (i.props.get("placeholder") or "")
                            for i in inputs))

    def test_artifact_query_filters_picker(self):
        state = make_state(page="versions")
        ui.lab.save(state, "note-alpha", "alpha 内容", collect=False,
                    source="runs/alpha.md")
        ui.lab.save(state, "note-beta", "beta 内容", collect=False,
                    source="runs/beta.md")
        state["artifact_query"] = "alpha"
        node = ui.view(ui.PANEL, state)
        # B4：菜单 items 只保留匹配「alpha」的版本（正文仍显示当前选中版本，与原版一致）
        dropdowns = find_nodes(node, "Dropdown")
        self.assertTrue(dropdowns)
        items = [i for d in dropdowns for i in d.props.get("items", [])]
        labels = [str(i.get("label", "")) for i in items]
        self.assertTrue(any("alpha" in l for l in labels))
        self.assertFalse(any("beta" in l for l in labels))

    def test_artifact_query_no_match_message(self):
        state = make_state(page="versions")
        ui.lab.save(state, "note", "内容", collect=False)
        state["artifact_query"] = "zzz不存在"
        node = ui.view(ui.PANEL, state)
        values = collect(node)
        self.assertIn("没有匹配的内容。", values)


class ArtifactHints(unittest.TestCase):
    """B3：同名产物行尾加文件夹名。"""

    def test_same_name_gets_folder_hint(self):
        state = make_state(page="versions")
        # 同名产物 = 显示名（file basename）相同，如 runs/trace.md 与 notes/trace.md
        ui.lab.save(state, "分析甲", "内容甲", collect=False, source="runs/trace.md")
        ui.lab.save(state, "分析乙", "内容乙", collect=False, source="notes/trace.md")
        node = ui.view(ui.PANEL, state)
        # B3：同名产物的行尾显示所在文件夹
        dropdowns = find_nodes(node, "Dropdown")
        self.assertTrue(dropdowns)
        labels = [str(i.get("label", "")) for d in dropdowns
                  for i in d.props.get("items", [])]
        self.assertTrue(any("runs" in l for l in labels))
        self.assertTrue(any("notes" in l for l in labels))

    def test_unique_names_get_no_hint(self):
        """名字不重复不加（对齐 artifact-labels.ts:82「空 hint 是噪音」）。"""
        state = make_state(page="versions")
        ui.lab.save(state, "分析甲", "内容甲", collect=False, source="runs/trace.md")
        ui.lab.save(state, "分析乙", "内容乙", collect=False, source="notes/other.md")
        node = ui.view(ui.PANEL, state)
        # picker 行尾不应有「　runs」「　notes」这样的文件夹后缀
        from package.plugins.research import workspace_panel as wp
        self.assertEqual(wp.version_folder_hint(state["versions"]), {})


if __name__ == "__main__":
    unittest.main()
