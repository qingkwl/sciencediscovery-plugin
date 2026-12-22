"""SD IdeaTree top-down layout, rendered as an inert, host-served diagram."""

import asyncio
from base64 import b64encode
import gzip
from hashlib import sha256
from html import escape
import unicodedata
from jiuwenswarm.extensions_v2.webui.resources import complete_before_cancel
from .lab import graph, pruned_at


def label(value, width):
    result = ""
    for ch in value:
        if ord(ch) < 32:
            continue
        width -= 2 if unicodedata.east_asian_width(ch) in ("F", "W") else 1
        if width < 0:
            return escape(result + "…")
        result += ch
    return escape(result)


def svg(state):
    tree = graph(state)
    row = 0
    data = {}

    def place(node, level):
        nonlocal row
        kids = [place(k.index, level + 1) for k in tree.get_children(node)]
        if not kids:
            x = row
            row += 1
        else:
            x = (min(kids) + max(kids)) / 2
        data[node] = (x, level)
        return x

    place(0, 0)
    width = max(560, row * 194 + 22)
    height = max(135, max(x[1] for x in data.values()) * 110 + 112)
    out = [
        f'''<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">
<defs><pattern id="grid" width="14" height="14" patternUnits="userSpaceOnUse"><circle cx="7" cy="7" r=".92" fill="#d8e0ee"/></pattern></defs>
<rect width="100%" height="100%" fill="#f7f9fc" rx="12"/><rect width="100%" height="100%" rx="12" fill="url(#grid)"/>
<g font-family="system-ui, sans-serif">'''
    ]
    pos = {
        i: (
            width / 2 + (x - (row - 1) / 2) * 194,
            (height - 78 - 110 * max(s[1] for s in data.values())) / 2 + y * 110,
        )
        for i, (x, y) in data.items()
    }
    for i, b in enumerate(state["branches"]):
        if i:
            x, y = pos[b["parent"]]
            u, v = pos[i]
            color = "#4d91ed" if i == state["active"] else "#bac8d9"
            out.append(
                f'<path d="M{x} {y + 78} C{x} {v - 16} {u} {v - 22} {u} {v - 4}" fill="none" stroke="{color}" stroke-width="1.5"/><path d="M{u - 3.5} {v - 6}h7l-3.5 6z" fill="{color}"/>'
            )
    for i, b in enumerate(state["branches"]):
        x, y = pos[i]
        chosen = i == state["active"]
        kind = "主问题" if not i else "建议分支" if b.get("suggested") else "子问题"
        if i and b.get("kind"):
            kind = b["kind"]
        fg = "#146bdb" if chosen else "#65758c"
        fill = "#f1f7ff" if chosen else "white"
        line = "#5098f5" if chosen else "#d7dfea"
        num = len(b["notes"])
        dot = "#1f9d7a" if num else "#b1bdcf"
        info = f"{num} 条证据" if num else "待收集证据"
        if b.get("kind"):
            info = (
                "加权得分 " + str(b["score"])
                if b.get("score") is not None
                else "研究思路"
            )
        if pruned_at(state, i) is not None:
            kind = "已剪枝"
            fg = line = "#977447"
            fill = "#fff9ef"
        out.append(f'''<g transform="translate({x - 88} {y})">
<rect x="0" y="2" width="176" height="78" rx="10" fill="#253b61" opacity=".05"/>
<rect width="176" height="78" rx="10" fill="{fill}" stroke="{line}" stroke-width="1.4"/>
<text x="12" y="19" font-size="11" fill="{fg}">{kind}　{i + 1:02}</text>
<text x="12" y="42" font-size="12" font-weight="600" fill="#182741">{label(b["name"], 24)}</text>
<circle cx="15" cy="61" r="3" fill="{dot}"/><text x="24" y="65" font-size="11" fill="#607289">{info}</text></g>''')
    return "".join(out) + "</g></svg>"


async def publish(ops, drawing):
    directory = await ops.ui.create_resource_dir()
    try:
        async with directory:
            await complete_before_cancel(
                asyncio.to_thread(
                    (directory.path / "tree.svg").write_text, drawing, encoding="utf-8"
                )
            )
        url = await ops.ui.asset_url("tree.svg", resource_id=directory.resource_id)
        return url, directory.resource_id
    except BaseException:
        await ops.ui.release_resources(directory.resource_id)
        raise


async def reader(ops, file):
    js = await ops.ui.asset_url("reader.js")
    mol = await ops.ui.asset_url("3Dmol.js")
    css = await ops.ui.asset_url("reader.css")
    from pathlib import Path

    # Optional viewer failures must not break documents or the base 3D reader.
    try:
        parts = sorted((Path(__file__).parent / "assets").glob("molstar-*.js"))
        inspect_js = " ".join([await ops.ui.asset_url(part.name) for part in parts])
        inspect_css = await ops.ui.asset_url("molstar.css")
    except (ValueError, OSError):
        inspect_js = inspect_css = ""
    import json
    from . import json_view
    from . import reader_font

    # The JSON notice is derived where the budget is known, not in the page:
    # over-budget and invalid documents get their notice server-side, local
    # files fall back to the component's own mirror of the same rule.
    json_notice = ""
    content = file.get("content") or ""
    if content and (file.get("name") or "").lower().endswith(".json"):
        view = json_view.build_view(content)
        if view.get("truncated"):
            json_notice = "文件超过表格显示预算，已按原文显示，可下载后查看。"
        elif view.get("invalid"):
            json_notice = "JSON 解析失败，文件可能被截断，已按原文显示。"

    payload = (
        json.dumps(
            dict({k: file.get(k) or "" for k in ("name", "content", "mimeType")},
                 experimentSource=file.get("experimentSource") is True, report=file.get("report"),
                 readerFont=reader_font.normalize_reader_font_size(file.get("readerFont")),
                 jsonNotice=json_notice),
            ensure_ascii=False,
        )
        .replace("<", r"\u003c")
        .replace(">", r"\u003e")
        .replace("&", r"\u0026")
    )
    if len(payload.encode()) > 12_000_000:
        raise ValueError("编码后预览超过 12 MB，请下载后在阅读器打开。")
    parts = {}
    if len(payload.encode()) >= 990_000:
        compressed = await asyncio.to_thread(gzip.compress, payload.encode(), compresslevel=5)
        scripts, parts = fragmented(compressed, reader=(mol, js))
        payload = ""
    else:
        scripts = f'<script src="{escape(mol)}"></script><script src="{escape(js)}"></script>'
    contents = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src data:; font-src data:; connect-src 'none'; frame-src 'self'; base-uri 'none'; form-action 'none'">
<meta name="referrer" content="no-referrer"><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="stylesheet" href="{escape(css)}"></head>
<body><div id="root"></div><script type="application/json" id="data" data-mol-js="{escape(inspect_js)}" data-mol-css="{escape(inspect_css)}">{payload}</script>{scripts}</body></html>"""
    return await publish_html(ops, contents, parts)


async def export_page(ops, state, token):
    from . import evidence

    number = state.get("export_version")
    extra = ""
    materials = None
    if number:
        selected = next((v for v in state["versions"] if v["id"] == number), {})
        if state.get("export_project"):
            from . import programs
            try:
                materials = await evidence.project_reproduction(ops, selected, state["export_project"], state.get("experiments", []))
            except (programs.ExperimentError, KeyError, TypeError, ValueError) as exc:
                message = str(exc) if isinstance(exc, programs.ExperimentError) else "记录不完整，无法核验。"
                return await publish_html(ops, (
                    '<meta charset="utf-8"><main style="font:15px/1.7 system-ui;margin:32px">'
                    f'<h3>未生成 v{int(number)} 复算包</h3><p>{escape(message)}</p>'
                    '<p>回到「成果」重新选择复算方式，也可导出不附项目文件的普通研究包。</p></main>'
                ))
        else:
            materials = evidence.reproduction(state, selected)
        if not materials:
            return await publish_html(ops, '<meta charset="utf-8"><p>该版本缺少可核验的草案或源码，请返回成果页重新选择。</p>')
        extra = (f"<p>含 v{int(number)} 的基线、评估器、优选代码及测试分片。"
                 "请先审阅代码，仅在隔离环境复算。下载不会执行代码。</p>")
        if materials[1].get("mode") == "test_gate":
            extra = (f"<p>含 v{int(number)} 的冻结测试、实际基线、优选代码和分组记录。"
                     "请核对分享权限，仅在隔离环境复算。下载不会执行代码。</p>")
        elif materials[1].get("mode") == "dataset_metric":
            extra = (f"<p>含 v{int(number)} 的完整 CSV、分片、基线及优选代码。"
                     "请核对分享权限，仅在隔离环境复算。下载不会执行代码。</p>")
        elif "replay.json" in materials[0]:
            method = "openevolve" if materials[1]["method"] == "open" else "puct"
            extra += (
                '<h3>在 WorkSwarm 复算</h3><p>先在原版 SD 导入研究包，从产物下载 '
                'baseline.py、candidate.py、evaluate.py 和 replay.json，放入新任务的 work 目录。'
                '在主对话发送下面的命令，核对代码后确认运行。</p>'
                f'<code>Evolve：--algorithm {method} work/replay.json</code>'
                '<p>只实测基线与优选，不调用模型生成新候选。用 run.json 核对留出集结果。</p>'
            )
    raw = await asyncio.to_thread(evidence.archive, state, token, reproduce=materials)
    nodes = sum(
        len((branch.get("research") or {}).get("nodes", []))
        for branch in state["branches"]
    )
    parts = {}
    if len(raw) < 742_500:
        payload = b64encode(raw).decode("ascii")
        link = f'<a href="data:application/gzip;base64,{payload}" download="ScienceDiscovery.sdresearch">下载 .sdresearch</a>'
    else:
        link, parts = fragmented(raw)
    disclosure = ("附有所选实验的项目基线和评估器，未附加其他项目文件或完整会话。"
                  if materials and state.get("export_project") else "未附加完整会话和项目原文件。")
    if materials and materials[1].get("mode") == "test_gate":
        disclosure = "此包包含项目测试源码，不含完整会话。"
    elif materials and materials[1].get("mode") == "dataset_metric":
        disclosure = "此包包含原始数据集，不含完整会话。"
    html = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
    <meta name="referrer" content="no-referrer">
    <style>body{{color-scheme:light dark;color:CanvasText;background:Canvas;font:14px/1.7 system-ui;margin:32px auto;width:86%;max-width:530px}}
    h2{{font-size:21px;margin:6px 0}}small{{color:#6480ac}}p{{opacity:.76}}
    a{{display:inline-block;font-weight:600;background:#315ae8;color:white;border-radius:9px;padding:8px 18px;text-decoration:none;margin-top:12px}}</style>
    <small>ScienceDiscovery　/　研究包</small><h2>{escape(evidence.export_title(state, materials))}</h2>
    <div>{len(state["branches"])} 个分支　·　{nodes} 个研究树节点　·　{len(state.get("versions", []))} 个版本　·　{len(raw) / 1024:.1f} KB</div>
    <p>包含本会话的研究树、证据、演化记录、成果正文、已保存的文件快照及溯源。可能包含敏感内容，分享前请检查。{disclosure}</p>
    {extra}{link}</html>"""
    return await publish_html(ops, html, parts)


def fragmented(raw, reader=None):
    """Use one capability directory per document. Only Base64 enters the part scripts."""
    if len(raw) > 3_120_000:
        hint = "请在阅读器打开本地文件。" if reader else "请改用普通导出并单独保存原始数据。"
        return "<p>内容超过宿主单个资源目录的 4 MiB 限制。" + hint + "</p>", {}
    files = {}
    scripts = []
    for pos in range(0, len(raw), 720_000):
        name = f"part-{len(files)}.js"
        data = b64encode(raw[pos:pos + 720_000]).decode("ascii")
        files[name] = f'document.getElementById("sd-parts").append("{data}");'
        scripts.append(f'<script src="{name}"></script>')
    viewer = (f' data-mol="{escape(reader[0])}" data-reader="{escape(reader[1])}"'
              if reader else "")
    prefix = (f'<p role="status" id="sd-load">正在校验文件…</p>'
              f'<script type="application/json" id="sd-parts" data-sha="{sha256(raw).hexdigest()}"'
              f' data-bytes="{len(raw)}"{viewer}></script>')
    from pathlib import Path
    files["assemble.js"] = (Path(__file__).parent / "assets" / "assemble.js").read_text(encoding="utf-8")
    return prefix + "".join(scripts) + '<script src="assemble.js"></script>', files


def _write_page(path, contents, parts):
    files = {"index.html": contents, **(parts or {})}
    sizes = [len(text.encode()) for text in files.values()]
    if max(sizes) > 1024**2 or sum(sizes) > 4 * 1024**2:
        raise ValueError("超过宿主界面资源限制。")
    for name, text in files.items():
        (path / name).write_bytes(text.encode())


async def publish_html(ops, contents, parts=None):
    directory = await ops.ui.create_resource_dir()
    try:
        async with directory:
            await complete_before_cancel(asyncio.to_thread(_write_page, directory.path, contents, parts))
        return await ops.ui.asset_url(
            "index.html", resource_id=directory.resource_id
        ), directory.resource_id
    except BaseException:
        await ops.ui.release_resources(directory.resource_id)
        raise


def score_svg(run):
    items = run["items"]
    top = max(items, key=lambda x: x["score"])["score"]
    baseline = items[0]["score"]
    depth = []
    for x in items:
        depth.append(0 if x["parent"] is None else depth[x["parent"]] + 1)
    out = [
        """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 232" width="640" height="232">
    <defs><linearGradient id="shade" x1="0" x2="0" y1="0" y2="1"><stop stop-color="#286cf0" stop-opacity=".18"/><stop offset="1" stop-color="#286cf0" stop-opacity=".015"/></linearGradient></defs>
    <rect x=".5" y=".5" width="639" height="231" rx="14" fill="#f8faff" stroke="#e1e8f5"/>
    <g font-family="system-ui,sans-serif" fill="#63738c" font-size="12">"""
    ]
    for i, (name, value) in enumerate(
        [
            ("最佳覆盖率", f"{top:.1%}"),
            ("提升（百分点）", f"+{(top - baseline) * 100:.1f}"),
            ("候选", str(len(items)) + " / 32"),
            ("搜索深度", str(max(depth))),
        ]
    ):
        color = "#1461df" if not i else "#162943"
        out.append(
            f'<text x="{24 + 155 * i}" y="26">{name}</text><text x="{24 + 155 * i}" y="53" font-size="22" font-weight="650" fill="{color}">{value}</text>'
        )

    def y(v):
        return 194 - 114 * v

    for v in [0, 0.5, 1]:
        out.append(
            f'<path d="M55 {y(v)}H611" stroke="#d8e1f0" stroke-dasharray="4 4"/><text x="41" text-anchor="end" y="{y(v) + 4}">{v:.0%}</text>'
        )
    path = f"M55 {y(baseline)}"
    dots = []
    best = baseline
    for i, it in enumerate(items):
        x = 55 + 555 * i / max(1, len(items) - 1)
        value = it["score"]
        improved = not i or value > best
        best = value if improved else best
        path += f" H{x} V{y(best)}"
        color = "#236de9" if improved else "#98aec6"
        dots.append(
            f'<circle cx="{x}" cy="{y(value)}" r="4.5" stroke="white" stroke-width="1.6" fill="{color}"/>'
        )
        if i == run.get("selected", len(items) - 1):
            dots.append(
                f'<circle cx="{x}" cy="{y(value)}" r="8" stroke="#236de9" stroke-width="1.5" fill="none"/>'
            )
        if (
            i == 0
            or i == len(items) - 1
            or (i % max(1, (len(items) + 7) // 8) == 0 and x < 574)
        ):
            dots.append(f'<text x="{x}" y="216" text-anchor="middle">#{i + 1}</text>')
    out.append(
        f'<path d="{path} H611 V194 H55 Z" fill="url(#shade)"/><path d="{path} H611" stroke="#246bea" fill="none" stroke-width="2.4" stroke-linejoin="round"/>'
    )
    return "".join(out + dots) + "</g></svg>"
