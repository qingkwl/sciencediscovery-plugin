"""Only top-level, user-authored requests can edit the current research context."""

import re
from . import composer, lab, ideas

PHASE = {
    "literature": "文献调研",
    "design": "实验设计",
    "analysis": "数据分析",
    "review": "证据复核",
    "report": "研究报告",
    "tree": "研究树",
}
ALIASES = {
    "idea-tree": "tree",
    "idea-tree-team": "tree",
    "literature-searcher": "literature",
    "evidence-extractor": "review",
    "citation-reviewer": "review",
    "result-evaluator": "review",
    "computation-reviewer": "analysis",
    "report-writer": "report",
    "science-research-team": "design",
}
LEVEL = {1: "快速", 2: "标准", 3: "深入"}
STAGES = {
    "select_directions": "选择方向",
    "ideate": "提出假设",
    "design": "研究设计",
    "scientificValidity": "科学合理性评估",
    "evidenceReadiness": "证据准备度评估",
    "feasibility": "可行性评估",
    "aggregate": "综合评估",
    "propagate": "回传洞见",
    "complete": "已完成",
    "activity": "活性评估",
    "stability": "稳定性评估",
    "sustainability": "可持续性评估",
}


def current(s):
    return s["branches"][s["active"]]


def specify(q, skills):
    m = re.fullmatch(r"/(?:sd-)?([a-z-]+)(?:[\s：:]+(.*))?", q, re.I | re.S)
    if m and m[1].lower() in ALIASES:
        return ALIASES[m[1].lower()], (m[2] or "").strip()
    m = re.fullmatch(
        r"(?:请)?(?:使用|启动|创建|新建|开启)?(?:研究思路树|idea[- ]tree(?:-team)?|研究树)(?:[ ：:]+(.+))?",
        q,
        re.I | re.S,
    )
    if m:
        return "tree", (m[1] or "").strip()
    return composer.command(q, skills)


MAX_NODES = 10_000
_PARAM_PREFIX = re.compile(r"(?:研究参数|树参数|参数|调整参数)(?=$|[\s：:])")
_PARAM = re.compile(
    r"(?:(?:探索强度|探索模式)[ ：:=为]*)?(?P<level>快速|标准|深入)"
    r"|(?:研究模板[ ：:=为]*)?(?P<template>通用科学假设|水处理材料)"
    r"|(?:评分方向[ ：:=为]*)?(?P<direction>最大化|最小化)"
    r"|(?:最大)?深度[ ：:=为]*(?P<depth>\d{1,5})层?"
    r"|(?:最大)?节点(?:数量|数|上限)?[ ：:=为]*(?P<budget>\d{1,5})个?"
    r"|token\s*(?:上限|预算)[ ：:=为]*(?P<maxTokens>\d{1,10}|不设上限|不设|留空)"
)
# 「提示词 设计/汇总/回传：<文本>」——G6 三阶段覆盖，「默认」清除该阶段。
_PROMPT_PREFIX = re.compile(r"提示词(?=$|[\s：:])")
_PROMPT_STAGE = {
    "设计": "designPrompt",
    "汇总": "aggregatePrompt",
    "回传": "propagatePrompt",
}


def _prompt_param(s, q):
    prefix = _PROMPT_PREFIX.match(q)
    if not prefix:
        return None
    body = q[prefix.end():].lstrip(" \n\t,，、:：")
    m = re.fullmatch(r"(设计|汇总|回传)[ ：:=为]*(.*)", body, re.S)
    if not m:
        return "参数未修改。可发送「提示词 设计：<要求>」，或「提示词 设计：默认」恢复该阶段默认。"
    stage, text = m[1], m[2].strip()
    key = _PROMPT_STAGE[stage]
    if current(s).get("research") or s.get("idea_live"):
        return "当前研究已冻结参数。可发送「新课题：研究问题」另建研究。"
    if text in ("默认", "默认。", "清除"):
        s.pop(key, None)
        s["study_nonce"] = s.get("study_nonce", 0) + 1
        return f"已恢复{stage}阶段默认提示词。其他阶段不受影响。"
    if not text:
        return "参数未修改。提示词文本为空，或发送「提示词 设计：默认」恢复默认。"
    if len(text) > 1000:
        return f"参数未修改。提示词最多 1000 字（当前 {len(text)} 字）。"
    s[key] = text
    s["study_nonce"] = s.get("study_nonce", 0) + 1
    return f"已设置{stage}阶段提示词，仅覆盖该阶段的系统提示。"


def params(s, q):
    prefix = _PARAM_PREFIX.match(q)
    if not prefix and not re.match(
        r"(?:探索强度|最大深度|最大节点|评分方向|研究模板|探索模式|深度\s*\d|节点上限|token\s*(?:上限|预算))", q
    ):
        return None
    body = q[prefix.end():] if prefix else q
    cfg = {}
    while body := body.lstrip(" \n\t,，、:：。"):
        match = _PARAM.match(body)
        if not match:
            # Never apply the first half of a malformed command or a question.
            if not prefix:
                return None
            return "参数未修改。可发送「研究参数：快速 深度 3 节点 20 最大化」。"
        key = match.lastgroup
        value = match[key]
        if key == "level":
            key, value = "width", next(k for k, v in LEVEL.items() if v == value)
        elif key == "direction":
            value = "maximize" if value == "最大化" else "minimize"
        elif key == "maxTokens":
            # 「不设上限」清回 None；数字必须 ≥1（对齐原版 G2 范围）
            if value in ("不设上限", "不设", "留空"):
                value = None
            else:
                value = int(value)
                if value < 1:
                    return "参数未修改。token 上限应为 ≥1 的整数，或发送「token 上限 不设」。"
        elif key in ("depth", "budget"):
            value = int(value)
            title, lo, hi = ("最大深度", 1, 20) if key == "depth" else ("最大节点数", 2, MAX_NODES)
            if not lo <= value <= hi:
                return f"参数未修改。{title}应为 {lo}–{hi} 的整数。"
        if key in cfg:
            return "参数未修改。同一项请只设置一次。"
        cfg[key] = value
        body = body[match.end():]
    if not cfg:
        return "输入示例「研究参数：快速 深度 3 节点 20 最大化」。"
    if current(s).get("research") or s.get("idea_live"):
        return "当前研究已冻结参数。可发送「新课题：研究问题」另建研究。"
    s.update(cfg)
    s["study_nonce"] = s.get("study_nonce", 0) + 1
    c = ideas.config(s)
    direction = "最大化" if c["direction"] == "maximize" else "最小化"
    next_step = ("点「启动研究」运行一轮。" if ideas.plan(s) else "接下来请输入研究问题。")
    tokens = (
        f"，token 上限 {c['maxTokens']:,}" if c.get("maxTokens") is not None else ""
    )
    return (
        f"已设置研究树。{c['template']} · {LEVEL.get(c['width'], '手动')} · {direction}，"
        f"深度 {c['depth']}，最多 {c['budget']} 个节点{tokens}。{next_step}"
    )


_SKIP_LOOKUP = re.compile(
    r"不查文献|不要检索|无需检索|不联网"
    r"|(?<!不要)(?<!不能)(?<!不可)(?<!别)(?<!勿)(?<!不)跳过(?:文献)?检索"
    r"|(?:^|[.!;。！；\n])\s*(?:please\s+)?"
    r"(?:skip\s+(?:the\s+)?literature\s+(?:retrieval|search)"
    r"|(?:do\s+not|don't)\s+(?:retrieve\s+literature|search\s+(?:the\s+)?literature))"
    r"(?=\s*(?:[.,;!。！；，\n]|$))",
    re.I,
)


def begin(s, body):
    message = _select_topic(s, body)
    # Check the original request, including when resuming a pre-upgrade branch.
    b = current(s)
    if body and b.get("objective", b["name"]) == body[:2000] and _SKIP_LOOKUP.search(body):
        b["skip_lookup"] = True
    return message


def _select_topic(s, body):
    s.update(mode="tree", page="tree")
    b = current(s)
    if not body:
        return "请先补充研究问题，尚未提交研究。"
    if b.get("objective", b["name"]) == body:
        return "已定位现有课题，请根据真实研究记录回答。"
    if b["name"] != "主问题" or b.get("research"):
        old = next(
            (
                i
                for i, n in enumerate(s["branches"])
                if n.get("objective", n["name"]) == body
            ),
            None,
        )
        if old is not None:
            s["active"] = old
            return "已切换到该课题。"
        if len(s["branches"]) >= 100:
            return "当前会话已有 100 个分支，请另开会话。"
        b = dict(name=body.splitlines()[0][:60], notes=[], parent=0, topic=True)
        s["branches"].append(b)
        s["active"] = len(s["branches"]) - 1
    b.update(name=body.splitlines()[0][:60], objective=body[:2000])
    return "在主对话简述研究目标、约束和缺少的证据。下方会显示可操作的研究卡片，未启动前不得声称已评估，不生成假的树或分支。"


# A user's instruction to wait for a click applies to this chat turn only.
# Match whole sentences, never keywords in a hypothesis, quote or constraint.
_REGISTER = re.compile(
    r"(?:请)?(?:先)?(?:只|仅)(?:先)?登记(?:课题|研究问题|研究目标)?"
    r"(?:[，,]\s*(?:只)?回复[「“]?已登记[」”]?)?"
    r"(?:[，,]\s*(?:请)?等(?:待)?我(?:点击|点|确认)(?:启动研究|启动|开始)?)?"
    r"(?:[，,]\s*(?:请)?(?:暂不|不要|不)(?:调用工具|启动研究|启动|运行))?[。！!]?"
)


class SnapshotAnswer(composer.Notice):
    """A follow-up about an existing study. It does not request another card."""


class Registration(composer.Notice):
    """A register-only chat response with no host message attachment."""


def register_topic(s, body):
    """Keep explicit register-only requests local and out of the frozen study."""
    parts = re.split(r"(?<=[。！？!?\n])", body)
    if not any(_REGISTER.fullmatch(x.strip()) for x in parts):
        return composer.Notice(begin(s, body)), None
    kept = []
    after_control = False
    for part in parts:
        text = part.strip()
        if _REGISTER.fullmatch(text):
            after_control = True
        elif after_control and re.fullmatch(
            r"(?:请)?(?:不调用工具|不要调用工具|等(?:待)?我点击启动(?:研究)?)[。！!]?", text
        ):
            continue
        else:
            kept.append(part)
            if text:
                after_control = False
    topic = "".join(kept).strip()
    if not topic or topic == "主问题":
        return Registration("请补充具体研究问题，尚未登记。"), "local"
    if len(topic) > 2000:
        return Registration("课题超过 2000 字，尚未登记。请缩短后重试。"), "local"
    result = begin(s, topic)
    b = current(s)
    if b.get("objective", b["name"]) != topic:
        return Registration(result), "local"
    if b.get("research"):
        return Registration("已定位原研究，未启动新一轮。"), "local"
    return Registration("已登记课题，尚未运行。点击「启动研究」开始。"), "local"


def save_paper(s, i):
    b = current(s)
    rows = b.get("papers", {}).get("rows", [])
    if not 0 <= i < len(rows):
        return "文献编号不存在。"
    x = rows[i]
    note = (x["identifier"] + " · " + x["title"])[:280]
    if note in b["notes"]:
        return "该来源已记录。"
    if len(b["notes"]) >= 12:
        return "分支证据已满。"
    lab.remember(b, note)
    b.setdefault("citations", {})[note] = {
        k: v for k, v in x.items() if k != "abstract"
    }
    return "已记入分支证据，尚待核对原文。"


def accepted(s):
    b = current(s)
    return [b["citations"][x] for x in b["notes"] if x in b.get("citations", {})]


def prepare(s, q, skills):
    """Return user-safe instruction plus optional local action. No side effects on ordinary chat."""
    if not q and not skills:
        return None, None
    stage, body = specify(q, skills)
    if stage == "tree":
        # Explicit settings are local controls, never topics or search terms.
        if _PARAM_PREFIX.match(body):
            note = params(s, body)
            if note:
                s["mode"] = "tree"
                return Registration(note), "local"
        return register_topic(s, body)
    if stage in PHASE:
        s.update(mode=stage)
        if stage == "literature":
            s["page"] = "papers"
        return composer.Notice(
            "已进入" + PHASE[stage] + "，处理用户请求。只依据实际提供或查得的资料。"
        ), None
    if s.get("mode") == "off":
        return None, None
    note = local(s, q)
    if note:
        return composer.Notice(note), "local"
    if q.startswith("新课题："):
        return register_topic(s, q[4:].strip())
    if re.fullmatch("专家复核|请专家复核|双专家复核", q):
        return composer.Notice(
            "用户请求专家复核。确认卡片在主会话，尚未调用专家。"
        ), "review"
    m = re.fullmatch(r"(?:记录文献|引用文献|记为证据)\s*#?(\d{1,2})", q)
    if m:
        return composer.Notice(save_paper(s, int(m[1]) - 1)), "local"
    if s["mode"] != "tree" and not (
        current(s).get("research")
        and re.match(r"^(?:切换到?|进入)?(?:节点|假设)\s*#?\d", q)
    ):
        return None, None
    b = current(s)
    r = b.get("research")
    msg = params(s, q)
    if msg:
        return Registration(msg), "local"
    msg = _prompt_param(s, q)
    if msg:
        return Registration(msg), "local"
    if q in ("不查文献", "跳过检索", "不联网"):
        b["skip_lookup"] = True
        return composer.Notice("已选择不检索，区分假设和实测证据。"), None
    if q in (
        "启动研究",
        "开始研究",
        "继续研究",
        "继续下一轮",
        "连续运行",
        "运行全部轮次",
        "重试研究",
        "检索并启动",
    ):
        if not ideas.plan(s):
            return composer.Notice("没有可运行的课题或剩余轮次，按当前状态说明。"), None
        return composer.Notice(
            "将根据本次授权在主会话调用研究引擎。不要预测或编造评估结果。"
        ), {"检索并启动": "lookup", "连续运行": "all", "运行全部轮次": "all"}.get(
            q, "once"
        )
    if q in ("暂停研究", "停止研究"):
        return composer.Notice("按当前研究状态说明。"), "stop"
    if r:
        m = re.fullmatch(
            r"(?:切换到?|进入)?(?:节点|假设)\s*#?(\d{1,3})(?:[ ：:，,]+(.+))?", q, re.S
        )
        if m:
            i = int(m[1]) - 1
            if not 0 <= i < len(r["nodes"]):
                return composer.Notice("节点编号无效，保持原选中项。"), "local"
            s.update(mode="tree", page="tree")
            b["focus"] = i
            if not m[2]:
                return composer.Notice(f"已切换到研究节点 {i+1}。"), "local"
            return composer.Notice(
                "已切换真实研究节点，以选中节点的设计、评估和洞见为准。"
            ), None
        if not re.match(
            "^(?:新建分支|添加证据|记证据|切换分支|分支|回到主问题|返回上一级)", q
        ):
            return SnapshotAnswer(
                "从真实研究快照回答。没有额外运行，不生成新的树或候选列表。"
            ), None
    if b["name"] == "主问题" and not re.match(
        "^(?:新建分支|添加证据|记证据|切换分支|分支|回到主问题|返回上一级)", q
    ):
        return register_topic(s, q)
    return None, None


def facts(s):
    b = current(s)
    data = {"citations": accepted(s), "phase": PHASE.get(s["mode"])}
    if s["mode"] == "report":
        from . import report_refs
        data["references"] = report_refs.labels(report_refs.capture(s))
    r = b.get("research")
    if r:
        n = r["nodes"][b.get("focus", 0)]
        data["ideaTree"] = dict(
            objective=r["objective"],
            status=r["status"],
            round=r["round"],
            summary=r["nodes"][0].get("insight"),
            selected=b.get("focus", 0) + 1,
            hypothesis=n["hypothesis"],
            score=n.get("score"),
            stages=n["stages"],
            version=r.get("version"),
            nodes=[
                dict(i=i + 1, name=x["hypothesis"][:110], score=x.get("score"))
                for i, x in enumerate(r["nodes"][:20])
            ],
        )
    if s.get("origins"):
        data["continuity"] = dict(
            savedAt=s["origins"][-1]["time"], title=s["origins"][-1]["title"]
        )
    if s["mode"] == "analysis" and s.get("file_context"):
        data["file_context"] = s["file_context"]
    if s["mode"] in ("review", "design", "analysis", "report"):
        data["prior"] = [
            dict(
                version=v["id"],
                stage=v["stage"],
                text=v["text"][:900],
                annotations=[
                    dict(claim=x["text"], source=v["sources"][x["source"] - 1])
                    for x in v.get("claims", [])[:4]
                ],
            )
            for v in s.get("versions", [])
            if v["branch"] == s["active"]
        ][-3:]
    return data


def cite(s, q):
    """Attach an explicit statement to an existing version and its frozen source."""
    m = re.fullmatch(
        r"标注依据\s*[vV]?(\d{1,8})\s+证据\s*(\d{1,2})\s*[：:]\s*(.{1,350})", q, re.S
    )
    unbind = re.fullmatch(r"撤回标注\s*[vV]?(\d{1,8})\s+(\d{1,2})", q)
    if not (m or unbind):
        return "请输入「标注依据 v2 证据 1：成果中的原句」或「撤回标注 v2 1」。"
    vid, idx = map(int, (m or unbind).groups()[:2])
    v = next(
        (
            x
            for x in s.get("versions", [])
            if x["branch"] == s["active"] and x["id"] == vid
        ),
        None,
    )
    if v is None:
        return "没有找到当前分支的这份成果。"
    claims = v.get("claims", [])
    s.update(page="versions", version=vid, detail="trace", chat_target="trace")
    if unbind:
        if not 1 <= idx <= len(claims):
            return "标注编号不存在。"
        claims.pop(idx - 1)
        return f"已撤回 v{vid} 的标注，正文与原始证据仍保留。"
    quote = m[3].strip()
    if not quote or quote not in v["text"]:
        return "没有在留存正文中找到这段原句，未添加标注。"
    if not 1 <= idx <= len(v["sources"]):
        return "该版本没有这条证据，请核对溯源页的快照编号。"
    ref = dict(text=quote, source=idx, sha=lab.digest(v["sources"][idx - 1]))
    if ref in claims:
        return "这条标注已存在。"
    if len(claims) >= 20:
        return "该版本已有 20 条标注。"
    v.setdefault("claims", []).append(ref)
    return f"已关联 v{vid} 原句与证据 {idx}，关联由用户指定，未验证证据强度。"


def local(s, q):
    """Navigation and edits never create a new model-generated result."""
    b = current(s)
    if q.startswith(("标注依据", "撤回标注")):
        return cite(s, q)
    remove = re.fullmatch(r"撤回证据\s*#?([1-9]|1[0-2])", q)
    if remove:
        index = int(remove[1]) - 1
        if index >= len(b["notes"]):
            return "当前分支没有这条证据，请核对编号。"
        lab.withdraw(b, index)
        return f"已撤回当前分支证据 {index + 1}，历史版本保留原始引用。"
    if q in ("撤回证据", "撤回最后一条证据"):
        if not b["notes"]:
            return "当前分支没有证据。"
        lab.withdraw(b, -1)
        return "已撤回最后一条证据，历史版本保留原始引用。"
    if q in ("剪枝", "剪枝当前分支", "恢复分支"):
        if q == "恢复分支":
            ix = lab.pruned_at(s, s["active"])
            if ix is None:
                return "当前分支未剪枝。"
            s["branches"][ix].pop("pruned", None)
            return "已恢复分支。"
        if not s["active"]:
            return "主问题不能剪枝。"
        b["pruned"] = True
        return "已停止扩展该分支，历史成果保留。可回复「恢复分支」。"
    if q in ("记录节点", "记入分支", "记录当前节点"):
        r = b.get("research")
        if not r or not r.get("version"):
            return "当前分支没有可记录的节点。"
        n = r["nodes"][b.get("focus", 0)]
        note = (
            f"模型意见 · v{r['version']} · "
            + (n.get("insight") or n["hypothesis"])[:240]
        )
        if note in b["notes"]:
            return "此节点已经记录。"
        if len(b["notes"]) >= 12:
            return "分支证据已满。"
        lab.remember(b, note)
        return "已记录节点，模型意见仍需验证。"
    if q in ("图谱", "记忆图谱", "关联图谱", "查看图谱"):
        s["chat_target"] = "memory"
        return "图谱包含本次会话的研究节点、评估、引用和成果。"
    m = re.fullmatch(
        r"(查看成果|成果溯源|溯源|对比版本|对比|恢复版本|恢复成果)\s*[：:]?\s*[vV]?(\d{1,8})?(?:\s*(?:和|与|、|,|，| )\s*[vV]?(\d{1,8}))?",
        q,
    )
    if not m:
        return
    versions = {v["id"]: v for v in s.get("versions", []) if v["branch"] == s["active"]}
    vid = int(m[2]) if m[2] else max(versions, default=0)
    if vid not in versions:
        return "请指定当前分支保留的成果编号。"
    if m[1].startswith("恢复"):
        if not m[2] or m[3] or not lab.restore(s, vid):
            return "未恢复。请指定完整且非最新的历史版本，例如「恢复版本 v1」。"
        vid = s["seq"]
        note = f"已从 v{m[2]} 恢复为 v{vid}，保留原有版本。"
        detail = "trace"
    elif m[1].startswith("对比"):
        old = int(m[3]) if m[3] else max((i for i in versions if i < vid), default=0)
        if old not in versions or old == vid:
            return "请指定两个不同的有效版本，例如「对比 v1 和 v2」。"
        if m[3]:
            vid, old = old, vid
        s["against"] = old
        note = f"对比 v{old} 与 v{vid}。"
        detail = "diff"
    else:
        detail = "read" if m[1] == "查看成果" else "trace"
        note = f"已定位 v{vid}，内容摘要 {versions[vid]['sha'][:12]}。"
    s.update(page="versions", version=vid, detail=detail, chat_target=detail)
    return note
