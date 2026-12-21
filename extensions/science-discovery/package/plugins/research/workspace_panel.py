"""工作区文件面板的可直接补齐项（清单第 26 条，8 项）。

纯函数模块：分组定义、文件树过滤/计数/默认展开、产物同名 hint。
对齐原版 SD：
  file-tree.ts:97-112 filterFileTree——路径含词的文件保留、祖先目录保留、
  无匹配文件的目录丢弃；空白搜索不动树；全部不匹配返回 None。
  file-tree.ts:117-120 countFiles——目录行报告的数是它自己与所有子目录
  里的文件总数。
  artifact-labels.ts:86-103 artifactHints——同名产物行尾加所在文件夹名；
  名字不重复不加。
  WorkspacePanel.tsx:782-786 groups——任务 / 产物 / 工作区；任务组只在
  会话有运行记录时出现。
"""

# A1：分组页签。key → 该组的默认 page（插件现有页面归组）。
GROUPS = (
    ("task", "任务", "tree"),
    ("artifacts", "产物", "versions"),
    ("files", "工作区", "preview"),
)


def group_of_page(page):
    """page → 所属分组。研究树看板/任务记录归任务；成果归产物；
    文件树/预览归工作区；文献与 Evolve 不属于任何组（保留原导航）。"""
    if page in ("tree",):
        return "task"
    if page in ("versions",):
        return "artifacts"
    if page in ("preview",):
        return "files"
    return None


def has_runs(state):
    """任务组是否出现：任一分支有运行记录（对齐原版 task===undefined 不画）。"""
    return any(b.get("run") for b in state.get("branches", []))


def group_tabs(state):
    """当前可见的分组页签（A1）：任务组只在有运行记录时出现。"""
    runs = has_runs(state)
    return tuple(
        (key, label, default)
        for key, label, default in GROUPS
        if key != "task" or runs
    )


def current_group(state):
    return group_of_page(state.get("page"))


def filter_tree(tree_data, query):
    """C3：按路径过滤文件树（对齐 file-tree.ts prune）。

    返回 (过滤后的 tree_data 或 None)。None 表示没有任何匹配——与空工作区
    是两种回答。空白搜索原样返回。
    """
    needle = (query or "").strip().lower()
    if needle == "":
        return tree_data
    kept = [n for n in (_prune(n, needle) for n in tree_data) if n is not None]
    return kept or None


def _prune(node, needle):
    if node.get("kind") == "file":
        return node if needle in node.get("path", "").lower() else None
    children = [c for c in (_prune(x, needle) for x in node.get("children") or [])
                if c is not None]
    if not children:
        return None
    return dict(node, children=children)


def count_files(node):
    """C6：目录下的文件总数（含所有子目录，对齐 countFiles）。"""
    if node.get("kind") == "file":
        return 0
    total = 0
    for child in node.get("children") or []:
        if child.get("kind") == "file":
            total += 1
        else:
            total += count_files(child)
    return total


def annotate_tree(tree_data, query=None):
    """渲染前给目录行加递归文件数标注（C6），并按查询过滤（C3）。

    返回 (tree_data 或 None, matched)：
      matched=True 表示树有内容（原样或过滤后非空）；
      matched=False 表示查询无匹配（调用方写「没有匹配」）。
    """
    shown = filter_tree(tree_data, query)
    if shown is None:
        return None, False
    return [_annotate(n) for n in shown], True


def _annotate(node):
    if node.get("kind") == "file":
        return node
    count = count_files(node)
    title = node.get("title", "")
    if "（" not in title:
        title = f"{title}（{count}）"
    return dict(node, children=[_annotate(c) for c in node.get("children") or []],
                title=title)


def default_expanded(tree_data, expanded):
    """C5：顶层目录默认展开——expanded 里没有时补顶层目录的 key。"""
    keys = set(expanded or [])
    for node in tree_data:
        if node.get("kind") == "directory":
            keys.add(node["key"])
    return sorted(keys)


def version_folder_hint(versions):
    """B3：同名产物行尾加所在文件夹名（对齐 artifact-labels.ts artifactHints）。

    插件的「名字」是行显示名：file（如 runs/trace.md）或 turn。同名 = 显示
    名相同——原版是两个 artifact 的 fileName 相同。返回 {version_id: folder}，
    只在同名的版本多于 1 个且能取到文件夹时给。
    """
    def display(v):
        name = v.get("file") or v.get("turn") or ""
        return name.rsplit("/", 1)[-1] if "/" in name else name

    names = {}
    for v in versions:
        names.setdefault(display(v), []).append(v)
    hints = {}
    for peers in names.values():
        if len(peers) < 2:
            continue
        for v in peers:
            path = v.get("file") or ""
            folder = path.rsplit("/", 1)[0] if "/" in path else ""
            if folder:
                hints[v["id"]] = folder
    return hints


def filter_versions(versions, query):
    """B4：按产物名过滤版本列表（menu 里的行）。

    匹配用户在行上能看到的一切：turn（用户起的标题）、file（路径）、
    显示名（file 或 stage 文案——行上实际画的那个）。空白返回原列表。
    """
    needle = (query or "").strip().lower()
    if needle == "":
        return versions

    def display(v):
        name = v.get("file") or ""
        return name.rsplit("/", 1)[-1] if name else ""

    return [
        v for v in versions
        if needle in (v.get("turn") or "").lower()
        or needle in (v.get("file") or "").lower()
        or needle in display(v).lower()
    ]
