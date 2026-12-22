"""WorkSwarm project adapter for the SD custom_script, test_gate and dataset_metric domains."""

import asyncio, json, math, re, tempfile, threading, uuid
from pathlib import Path, PurePosixPath
from . import lab


class ExperimentError(ValueError):
    pass


class OversizedCandidate(ExperimentError):
    """Discard only this generation. Its usage still counts toward the budget."""


MAX_PROGRAM_BYTES = 12_000
MAX_PROGRAM_REPLY = 64_000


def program_reply(reply):
    """Measure the complete source inside a single Markdown wrapper, never a prefix."""
    if len(reply.encode()) <= MAX_PROGRAM_BYTES:
        return reply
    match = re.fullmatch(r"```(?:python|py)?[ \t]*\r?\n(.*)\r?\n```", reply.strip(), re.S | re.I)
    if match and "```" not in match[1] and len(match[1].encode()) <= MAX_PROGRAM_BYTES:
        return reply
    raise OversizedCandidate("候选代码超过 12,000 字节。")


class BudgetExhausted(ExperimentError):
    """The next generation was not submitted. No candidate was attempted."""


class SearchDisconnected(ExperimentError):
    """The host connection ended without returning a final result."""


# See SD packages/schema/src/evolve-budget.ts. The larger ceiling is
# opt-in and does not change reasoning options on the host's provider.
EXTENDED = {"puct": 96_000, "openevolve": 128_000}
RUN_TOKENS = 600_000


MAX_EXPANSIONS = 40
MAX_WORKERS = 8


def parallelism(rounds, workers):
    if type(rounds) is not int or not 1 <= rounds <= MAX_EXPANSIONS:
        raise ExperimentError("程序实验支持 1–40 次扩展。")
    if type(workers) is not int or not 1 <= workers <= MAX_WORKERS:
        raise ExperimentError("并行数应为 1–8 的整数。")
    # Keep one-worker smoke runs and previous designs replayable.
    if workers > 1 and (rounds < 4 * workers or rounds % workers):
        raise ExperimentError(
            f"{workers} 个工作器需至少 {4 * workers} 次扩展，扩展数须为 {workers} 的倍数。"
        )
    return workers


def worker_hint(rounds, current):
    if current > 1:
        return "每批同步执行。发送「并行 1」可改为串行。"
    for workers in range(2, MAX_WORKERS + 1):
        try:
            parallelism(rounds, workers)
        except ExperimentError:
            continue
        return f"发送「并行 {workers}」可改为并行。"
    return ""


def budget(d):
    extended = (d.get("kind") == "program" and not d.get("local")
                and d.get("extended") is True)
    total = d.get("tokenBudget", RUN_TOKENS) if d.get("kind") == "program" and not d.get("local") else RUN_TOKENS
    if type(total) is not int or not 1 <= total <= RUN_TOKENS:
        raise ExperimentError("程序实验总预算应为 1 至 600,000 token 的整数。")
    return dict(
        maxTokensPerCall=EXTENDED[d["algorithm"]] if extended else 16_000,
        modelTimeoutSeconds=900 if extended else 120,
        timeoutSeconds=7200 if extended or (d.get("generation") and not d.get("local")) else 1200,
        maxTokens=total,
    )


def model_options(d):
    opts = dict(program=d.get("kind") == "program")
    if opts["program"] and d.get("extended") and not d.get("local"):
        opts["limits"] = budget(d)
    if opts["program"] and d.get("generation") and not d.get("local"):
        opts["generation"] = d["generation"]
    if d.get("writerRoute") and not d.get("local"):
        opts["writer"] = d["writerRoute"]
    return opts


def path(name, suffix):
    if (
        not isinstance(name, str)
        or not re.fullmatch(r"[\w. /-]{1,160}", name)
        or any(t.startswith(".") or not t for t in name.split("/"))
        or PurePosixPath(name).suffix != suffix
    ):
        raise ExperimentError("仅支持项目内相对路径，请检查实验清单和 Python 文件名。")
    return name


def _snapshot_bytes(file, sid, name, limit):
    """Read only a live WorkSwarm session snapshot, never fetch a URL."""
    import hashlib
    import os
    import stat
    from urllib.parse import parse_qs, urlsplit
    from jiuwenswarm.common.file_download_token import validate_file_download_token

    url = urlsplit(file["downloadUrl"])
    if (
        not isinstance(sid, str)
        or not sid.strip()
        or url.scheme
        or url.netloc
        or url.path != "/file-api/download"
        or file.get("path") != name
    ):
        raise ValueError
    (token,) = parse_qs(url.query, max_num_fields=4)["token"]
    asset = validate_file_download_token(token, session_id=sid, check_expiry=True)
    if (
        not asset
        or asset.get("kind") != "verified_asset_v1"
        or asset.get("sid") != sid
        or asset.get("exp", 0) <= 0
        or asset.get("name") != PurePosixPath(name).name
        or asset.get("size") != file.get("size")
        or not 0 < asset["size"] <= limit
    ):
        raise ValueError
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(
        os.open(asset["path"], flags | getattr(os, "O_NONBLOCK", 0)), "rb"
    ) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size != asset["size"]:
            raise ValueError
        data = stream.read(limit + 1)
    if (
        len(data) != asset["size"]
        or "sha256:" + hashlib.sha256(data).hexdigest() != asset["digest"]
    ):
        raise ValueError
    return data


async def workspace_bytes(ops, name, limit, *, reply=None):
    """The host inlines at most 16 KiB, then serves signed UTF-8 snapshots."""
    if reply is None:
        reply = await ops.session.read_file(path=name)
    status = reply.get("status")
    if status == "missing":
        raise ExperimentError(
            f"找不到 {name}，请核对工作区相对路径。无项目会话可用 work/文件名。"
        )
    if status == "forbidden":
        raise ExperimentError("宿主拒绝读取文件，请检查当前工作区和文件权限。")
    if status == "unavailable":
        raise ExperimentError("当前会话未绑定可用工作区，请在生成文件的会话中重试。")
    file = reply.get("file") or {}
    size = file.get("size")
    if status == "too_large" and limit > 1024**2:
        raise ExperimentError("文件超过宿主文本读取的 1 MiB 限制，请在 SD 阅读器中打开。")
    if status == "too_large" or (isinstance(size, int) and size > limit):
        raise ExperimentError(f"文件超过 {limit} 字节上限，请选用较小的文件。")
    if status not in (None, "ready", "ok") or file.get("truncated"):
        raise ExperimentError("无法完整读取文件，请检查文件类型和 UTF-8 编码。")
    if isinstance(file.get("content"), str):
        data = file["content"].encode("utf-8")
        # WorkSwarm decodes inline text with utf-8-sig. Preserve the actual bytes.
        if size == len(data) + 3:
            data = b"\xef\xbb\xbf" + data
    elif status == "ready" and file.get("downloadUrl"):
        try:
            data = await asyncio.to_thread(
                _snapshot_bytes, file, ops.session_context.session_id, name, limit
            )
        except Exception:
            raise ExperimentError(
                "宿主文件快照校验失败，请在当前会话重新验证文件。"
            ) from None
    else:
        raise ExperimentError("未取得文件正文，请检查工作区相对路径。")
    if len(data) > limit or (size is not None and len(data) != size):
        raise ExperimentError("读取的文件大小不一致，请确认文件已写入完成。")
    try:
        data.decode("utf-8")
        if b"\0" in data:
            raise ValueError
    except ValueError:
        raise ExperimentError("需要 UTF-8 文本文件，不支持二进制内容。") from None
    return data


async def read_file(ops, name, limit):
    try:
        text = (await workspace_bytes(ops, name, limit)).decode("utf-8-sig")
        if not text.strip():
            raise ValueError
        return text
    except ExperimentError:
        raise
    except Exception:
        raise ExperimentError(
            f"宿主无法完整读取 {name}，请检查项目路径、编码和大小（上限 {limit} 字节）。"
        ) from None


def import_rules(m):
    """An empty list forbids imports. Omission preserves legacy scorecards."""
    if "allowedImports" not in m:
        return {}
    import keyword
    names = m["allowedImports"]
    if (not isinstance(names, list) or len(names) > 40
            or not all(isinstance(n, str) and re.fullmatch(r"[A-Za-z_]\w{0,63}", n, re.ASCII)
                       and not keyword.iskeyword(n) for n in names)
            or len(set(names)) != len(names)):
        raise ExperimentError("allowedImports 须为不重复的 Python 顶层模块名数组，最多 40 个。")
    return {"allowedImports": sorted(names)}


def check_imports(d, code):
    if "allowedImports" in d:
        from .sciencediscovery_evolve.script_domain import import_problem
        problem = import_problem(code, d["allowedImports"])
        if problem:
            raise ExperimentError(problem + "。请核对 allowedImports 和程序源码。")


def import_label(d):
    if "allowedImports" not in d:
        return ""
    names = "、".join(d["allowedImports"])
    return "静态检查 · " + ("仅允许导入 " + names if names else "不允许导入模块") + "。"


def parse_manifest(src):
    try:
        m = json.loads(src)
        if not isinstance(m, dict):
            raise ValueError
        dataset = m.get("mode") == "dataset_metric"
        fields = "objective baseline candidates metric direction expansions workers mode "
        gated = m.get("mode") == "test_gate"
        fields += "entrypointPath frozenGlobs testCmd caseSplit" if gated else "datasetPath targetColumn split normalize" if dataset else "evaluator range allowedImports split"
        import_rules(m)
        if not dataset and not gated:
            split_rules(m)
        if set(m) - set(fields.split()) or m.get("mode", "custom_script") not in ("custom_script", "dataset_metric", "test_gate"):
            raise ValueError
        if dataset:
            from . import datasets
            datasets.settings(m)
        if gated:
            from . import gates
            suite = gates.settings(m)
            m.update(metric="tests", baseline=suite["entrypointPath"])
        metric = m.get("metric", "quality")
        direction = m.get("direction", "maximize")
        choices = m.get("candidates", [])
        rounds = m.get("expansions", len(choices) or 3)
        lo, hi = m.get("range", [0, 1])
        task = m["objective"]
        if (
            not isinstance(task, str)
            or not 1 <= len(task.strip()) <= 900
            or not re.fullmatch("[a-zA-Z][a-zA-Z0-9_]{0,47}", metric)
            or direction not in ("minimize", "maximize")
            or type(rounds) != int
            or not 1 <= rounds <= MAX_EXPANSIONS
            or not isinstance(choices, list)
            or (choices and len(choices) != rounds)
            or not all(
                type(v) in (float, int) and math.isfinite(v) for v in (lo, hi, hi - lo)
            )
            or lo >= hi
        ):
            raise ValueError
        aux = suite["frozenGlobs"] if gated else [
            path(m["datasetPath"], ".csv") if dataset else path(m["evaluator"], ".py")]
        names = [path(m["baseline"], ".py"), *aux, *(path(n, ".py") for n in choices)]
        if len({n.casefold() for n in names}) != len(names):
            raise ValueError
    except ExperimentError:
        raise
    except (ValueError, TypeError, KeyError, OverflowError):
        raise ExperimentError(
            "清单无效。请提供 objective、baseline、evaluator（数据集模式改用 datasetPath、targetColumn、metric 和 split），候选数应等于预算（1–40），指标范围必须递增。"
        ) from None
    workers = parallelism(rounds, m.get("workers", 1))
    return m, names, rounds, workers


async def load(ops, name):
    src = await read_file(ops, path(name, ".json"), 8192)
    m, names, rounds, workers = parse_manifest(src)
    data = [
        await read_file(
            ops, str(PurePosixPath(name).parent / f), (1_000_000 if f.endswith(".csv") else 64000) if i == 1 else 12000
        )
        for i, f in enumerate(names)
    ]
    meta = dict(
        **import_rules(m),
        **(split_rules(m) if m.get("mode", "custom_script") == "custom_script" else {}),
        input=name,
        objective=m["objective"],
        rounds=rounds, workers=workers,
        metric=m.get("metric", "quality"),
        direction=m.get("direction", "maximize"),
        bounds=m.get("range", [0, 1]),
        local=bool(m.get("candidates")),
        files=names,
        hashes=[lab.digest(x) for x in [src, *data]],
    )
    if m.get("mode") == "dataset_metric":
        from . import datasets
        info = datasets.settings(m)
        _, rows, _, _ = datasets.table(data[1], info)
        meta["dataset"] = dict(info, rows=len(rows))
    if m.get("mode") == "test_gate":
        from . import gates
        meta["testGate"] = gates.settings(m)
        end = 1 + len(m["frozenGlobs"])
        data[1:end] = [json.dumps(dict(zip(names[1:end], data[1:end])), ensure_ascii=False)]
    return meta, data


def seed_code(d):
    code = d.get("gateSeed" if d.get("testGate") else "datasetSeed")
    parent = d.get("baselineSource") or {}
    if (not (d.get("dataset") or d.get("testGate")) or d.get("local") or not isinstance(code, str)
            or not code.strip() or len(code.encode()) > 12000
            or lab.digest(code) != parent.get("sha")):
        raise ExperimentError("缺少完整的基线代码或摘要不匹配，请重新选择候选。")
    return code


async def frozen(ops, d):
    if d.get("draft"):
        from . import design
        return design.frozen(d)
    meta, data = await load(ops, d["input"])
    if (d.get("split") != meta.get("split") or d.get("allowedImports") != meta.get("allowedImports")
            or d["hashes"] != meta["hashes"] or d.get("dataset") != meta.get("dataset")
            or d.get("testGate") != meta.get("testGate")):
        raise ExperimentError("实验文件已变化，请重新发送实验清单并确认。")
    if (d.get("datasetSeed") is not None or d.get("gateSeed") is not None
            or ((d.get("dataset") or d.get("testGate")) and d.get("baselineSource"))):
        code = seed_code(d)
        source = d["baselineSource"]
        if (lab.digest(data[1]) != source.get("suiteSha" if d.get("testGate") else "datasetSha")
                or card(meta, data[1])["hash"] != source.get("scorecard")
                or card(d, data[1])["hash"] != source.get("scorecard")):
            raise ExperimentError("原始输入或评分规则已变化，请重新选择候选。")
        return [code, data[1]]
    return data


def capability():
    from .sciencediscovery_evolve.vendor.puct.sandbox import (
        detect_local_capability,
        sandbox_unusable_message,
    )

    cap = detect_local_capability()
    if cap.backend not in ("bwrap", "seatbelt"):
        # 拒绝句保持不变（既有文案断言依赖开头），按探测原因追加操作者诊断
        # （照 index.ts:338-344 的 sandboxUnusableMessage）。
        detail = cap.detail or cap.proc_detail
        raise ExperimentError(
            "没有可用的隔离执行环境。Linux 请启用 bubblewrap，macOS 需 sandbox-exec。已阻止直接运行。"
            + (f"（{sandbox_unusable_message(cap.bwrap_path, cap)}）" if detail else "")
        )
    return cap


# Positional slots are permuted by the upstream engine exactly once.
# Old drafts and manifests without a split keep their original scorecard.
_LEGACY = dict(rolloutShards=4, gateShards=4, testShards=2, seed=0, shardRows=0)
TUTORIAL = dict(rolloutShards=6, gateShards=12, testShards=6, seed=0, shardRows=1)
SPLIT_LIMITS = {"rolloutShards": (4, 64), "gateShards": (8, 64), "testShards": (0, 64),
                "seed": (0, 2**31), "shardRows": (1, 100000)}
SPLIT_SCHEMA = dict(type="object", additionalProperties=False, required=list(SPLIT_LIMITS),
                    properties={**{k: dict(type="integer", minimum=lo, maximum=hi)
                                   for k, (lo, hi) in SPLIT_LIMITS.items()},
                                "trainRows": {"anyOf": [{"type": "integer", "minimum": 1}, {"type": "null"}]}})


def split_rules(plan):
    if "split" not in plan:
        return {}
    s = plan["split"]
    if (not isinstance(s, dict) or s.keys() - SPLIT_SCHEMA["properties"].keys()
            or any(type(s.get(k)) is not int or not lo <= s[k] <= hi
                   for k, (lo, hi) in SPLIT_LIMITS.items())
            or s["gateShards"] < s["rolloutShards"]
            or (s.get("trainRows") is not None and
                (type(s["trainRows"]) is not int or s["trainRows"] < 1))):
        raise ExperimentError("请核对 split。探索 4–64 片，复评 8–64 片且不少于探索，测试 0–64 片，需指定 seed 和 shardRows。")
    return {"split": dict(s)}


def script_split(plan):
    return split_rules(plan).get("split", _LEGACY.copy())


def script_slots(plan, role):
    s = script_split(plan)
    start = s["rolloutShards"]
    if role == "test":
        start += s["gateShards"]
    elif role != "gate":
        raise ValueError(role)
    return range(start, start + s[role + "Shards"])


def script_cases(plan, slots):
    from .sciencediscovery_evolve.shard_roles import cases_for, total_slots
    part = script_split(plan)
    return cases_for(slots, total_slots(part), part["seed"])


def card(d, script):
    measure = dict(
        **import_rules(d),
        kind="custom_script",
        scriptCas="sha256:" + lab.digest(script),
        timeoutSeconds=8,
        split=script_split(d),
    )
    c = dict(
        schemaVersion=1,
        aggregate="weighted_sum",
        constraints=[],
        solvedThreshold=1.0,
        criteria=[
            dict(
                weight=1.0,
                name=d["metric"],
                id=d["metric"],
                measure=measure,
                direction=d["direction"],
                normalize=dict(kind="clamp", lo=d["bounds"][0], hi=d["bounds"][1]),
            )
        ],
    )
    if d.get("dataset"):
        from . import datasets
        c["criteria"][0].update(measure=datasets.criterion(d, script),
                                normalize=dict(kind=d["dataset"]["normalize"]))
    if d.get("testGate"):
        from . import gates
        c["criteria"][0].update(measure=gates.criterion(d, script), normalize=dict(kind="identity"))
    c["hash"] = "sha256:" + lab.digest(json.dumps(c, sort_keys=True))
    return c


def missing_result(message):
    """Expose only known exceptions, trusted labels and bounded line numbers."""
    if "It said: " not in message:
        if "SIGKILL" in message:
            return "评估进程被强制终止（SIGKILL）。请检查内存与 CPU 配额，逐批计算分片。"
        if "SIGSEGV" in message:
            return "评估进程崩溃（SIGSEGV）。请核对隔离环境中的二进制依赖。"
        if "exited with code 0" in message:
            return "评估器正常退出但未提交结果。请检查是否调用了评估入口，各分支都要写入 SCIENCE_AGENT_RESULT。"
    tail = message.rsplit("It said: ", 1)[-1]
    errors = re.findall(r"^(\w{1,40}Error)(?=:|$)", tail, re.M)
    hints = {
        "ModuleNotFoundError": "隔离目录中基线和后续候选都命名为 candidate.py。请用 import candidate，并检查依赖。",
        "ImportError": "请核对 candidate 的导出名称与隔离环境依赖。",
        "AttributeError": "请核对 candidate 的函数名和返回值类型。",
        "TypeError": "请核对参数、返回类型和 JSON 数值的可序列化性。",
        "NameError": "请核对变量名、函数名和导入语句。",
        "FileNotFoundError": "请检查文件路径。临时目录不包含其他项目文件。",
        "PermissionError": "请检查隔离访问范围，结果写入 SCIENCE_AGENT_RESULT。",
        "KeyError": "请核对键名。分片从 SCIENCE_AGENT_SHARDS 读取，结果写入 SCIENCE_AGENT_RESULT。",
        "TimeoutError": "评估脚本触发超时，请检查脚本中的计时限制。",
        "ValueError": "请检查输入范围、分片解析和函数定义域。",
        "ZeroDivisionError": "请检查积分端点、分母及相对误差在零值处的定义。",
        "OverflowError": "请检查数值溢出和输入范围。",
        "SyntaxError": "请检查 Python 语法。",
        "IndentationError": "请检查 Python 缩进。",
        "MemoryError": "请分批计算，减少内存占用。",
    }
    if errors and errors[-1] in hints:
        frames = re.findall(r'File "(?:[^"\n]*/)?(evaluate|candidate)\.py", line ([1-9]\d{0,5})\b', tail)
        where = ""
        if frames:
            file, line = frames[-1]
            where = ("评估器" if file == "evaluate" else "候选程序") + f"第 {line} 行，"
        return f"{where}{errors[-1]}。{hints[errors[-1]]}"
    return ("评估器没有输出结果。请把 JSON 写入 SCIENCE_AGENT_RESULT 指定的文件。"
            "遇到无效候选时写入 valid=false 和原因，再正常退出。")


def refreshed_evaluator(d, meta):
    """Only rebind a changed evaluator. Keep every other frozen input identical."""
    hashes = d.get("hashes") or []
    updated = meta.get("hashes") or []
    return (d.get("kind") == "program" and d.get("status") == "design"
            and d.get("step") == 1 and not any(d.get(k) for k in
                ("draft", "dataset", "testGate", "probe", "job", "baselineSource"))
            and len(hashes) >= 3 and len(hashes) == len(updated)
            and hashes[:2] == updated[:2] and hashes[3:] == updated[3:]
            and hashes[2] != updated[2] and d.get("files") == meta.get("files"))


def evaluator_problem(message):
    """Classify engine errors without exposing evaluator output or local paths."""
    if message.startswith("the evaluator wrote neither"):
        return missing_result(message)
    if message.startswith(("what the evaluator wrote is not parsable JSON",
                           "the JSON the evaluator wrote is not an object")):
        return "评估器输出格式错误。请写入一个含 valid 和 metrics 的 JSON 对象。"
    if message.startswith("the evaluator did not report criterion"):
        return "评估器未返回目标指标。请检查 metrics 中的名称是否与清单一致。"
    if message.startswith("the evaluator ran for over"):
        return "评估器运行超时。请减少每个分片的计算量后重新验证。"
    return "评估器执行失败。请检查脚本、依赖和结果文件格式，修正后重新验证。"


def measure(d, code, script, slots, stop=None):
    from .sciencediscovery_evolve.script_domain import ScriptError, _run_evaluator

    if stop and stop():
        raise InterruptedError
    if d.get("dataset"):
        from . import datasets
        return datasets.measure(d, code, script, slots, stop)
    check_imports(d, code)
    try:
        response = _run_evaluator(
            code,
            script,
            script_cases(d, slots),
            capability=capability(),
            timeout=8,
            should_stop=stop,
        )
    except ScriptError as exc:
        raise ExperimentError(evaluator_problem(str(exc))) from None
    metrics = response.get("metrics")
    result = metrics.get(d["metric"]) if isinstance(metrics, dict) else None
    if (
        response.get("valid") is not True
        or type(result) not in (int, float)
        or not math.isfinite(result)
        or not d["bounds"][0] <= result <= d["bounds"][1]
    ):
        raise ExperimentError("未得到有效指标，请核对评估器、分片和指标范围。")
    return result


def probe(d, data):
    if d.get("testGate"):
        from . import gates
        return gates.probe(d, data)
    baseline, script = data[:2]
    gate = script_slots(d, "gate")
    if d.get("dataset"):
        from . import datasets
        gate = datasets.indices(d["dataset"]["split"], "gate")
    try:
        a = measure(d, baseline, script, gate)
        b = measure(d, baseline, script, gate)
    except ExperimentError as exc:
        raise ExperimentError(f"基线试跑失败。{exc}") from None
    if a != b:
        raise ExperimentError("两次基线结果不一致，请固定随机种子后重试。")
    try:
        measure(d, "raise RuntimeError('invalid candidate')", script, gate)
    except ExperimentError:
        return dict(value=a, backend=capability().backend)
    raise ExperimentError("评估器仍接受损坏的候选，请在加载失败时返回 valid=false。")


def describe(d):
    return (import_label(d) if d["step"] == 1 else "") + _describe(d)


def _describe(d):
    metric = d["metric"] + (
        " 越低越好" if d["direction"] == "minimize" else " 越高越好"
    )
    if d.get("testGate"):
        g = d["testGate"]
        if d["step"] == 1:
            origin = (d["author"] + " · 重新验证基线，后续由模型生成新候选。" if d.get("gateSeed") else "")
            return (origin + f"按测试通过率择优 · 改进 {g['entrypointPath']}。冻结 " + "、".join(g["frozenGlobs"])
                    + f"。首次确认会自动准备计算依赖，随后隔离执行 {g['testCmd'][0]}，检查基线和置空函数的结果。")
        if d["step"] == 2:
            probe = d["probe"]
            cases = probe["cases"]
            return (f"{probe['backend']} · {cases['count']} 项测试。探索 {cases['rollout']['count']} 项，"
                    f"复评 {cases['gate']['count']} 项，留出 {cases.get('test', {}).get('count', 0)} 项。"
                    f"基线复评通过率 {probe['value']:.2%}，置空函数体后 {probe['damaged']:.2%}。")
    info = d.get("dataset")
    if info:
        metric = f"{info['rows']} 行 · 预测 {info['targetColumn']} · {metric}"
    if d["step"] == 1:
        if info:
            if d.get("datasetSeed"):
                return (f"{d['author']} · {metric}。沿用原分片，重新验证基线。"
                        "确认预算后由会话模型生成新候选，原项目候选不会重复运行。")
            return (f"{metric}。{d['files'][0]} · {d['files'][1]}。请核对代码。首次确认会检查计算环境，"
                    "可能需要几分钟。随后隔离复评两次基线，并验证无效候选。")
        if d.get("draft"):
            label = f"节点 {d['link']['number']} · " if d.get("link") else ""
            if d.get("baselineSource"):
                label += d["author"] + " · 模型生成新候选 · "
            return label + metric + "。请核对代码。确认后隔离试跑两次基线，并验证无效候选会被拒绝。"
        return (
            ("节点 " + str(d["link"]["number"]) + " · " if d.get("link") else "")
            + metric
            + "。清单 "
            + d["input"]
            + "，文件 "
            + "、".join(d["files"][:4])
            + (f" 等 {len(d['files'])} 个" if len(d["files"]) > 4 else "")
            + "。请先核对代码。确认后在隔离环境运行基线和无效候选。"
        )
    if d["step"] == 2:
        if info:
            part = info["split"]
            return (f"{d['probe']['backend']} · 两次基线 {metric}，实测 {d['probe']['value']:.6g}。无效候选已拒绝。"
                    f"探索 {part['rolloutShards']} 片 · 复评 {part['gateShards']} 片 · 留出 {part['testShards']} 片，"
                    f"每片 {part['shardRows']} 行。")
        part = script_split(d)
        return f"{d['probe']['backend']} · 两次基线复评 {metric}，实测 {d['probe']['value']:.6g}。无效候选已拒绝。探索、复评、测试各分配 {part['rolloutShards']}、{part['gateShards']}、{part['testShards']} 个分片，种子 {part['seed']}。"
    limits = budget(d)
    policy = d.get("generation") or {}
    level = policy.get("reasoningLevel")
    label = {"off": "关闭", "on": "开启", "minimal": "最低", "low": "低", "medium": "中", "high": "高",
             "xhigh": "很高", "max": "最高"}.get(level, "服务商默认")
    return (
        f"{d['algorithm']} · 最多 {d['rounds']} 次扩展 · {d.get('workers', 1)} 个工作器。"
        + worker_hint(d["rounds"], d.get("workers", 1))
        + (
            "使用项目候选，不调用额外模型。"
            if d["local"]
            else (
                f"将任务、代码和评估反馈交给 {d['model']}，最多 {d['rounds']} 次额外生成请求。"
                f"推理设置：{label}。{policy.get('note', '')}每次输出上限 {limits['maxTokensPerCall']:,} token（含推理），"
                f"最长 {limits['modelTimeoutSeconds']} 秒。总预算 {limits['maxTokens']:,} token，"
                f"{limits['timeoutSeconds']//60} 分钟。"
                + ("余额不足下一批预留时停止生成，保留有效候选做独立测试。"
                   if d["rounds"] * limits["maxTokensPerCall"] > limits["maxTokens"] else "")
                + ("使用流式接口，可能增加费用。" if d.get("extended") else "回复「提高预算」可减少推理截断。")
            )
        )
        + "确认后在隔离环境运行。"
    )


class RolloutPlan:
    """Rotate exploration tasks across workers, without moving gate/test shards."""

    name = "SD-rollout"

    def plan(self, n_workers, round_index, keys):
        from .engine_lib.agentdescent.parallel import DataParallel, WorkUnit

        if n_workers <= len(keys):
            return DataParallel().plan(n_workers, round_index, keys)
        if not keys:
            raise ExperimentError("缺少探索分片，无法启动并行实验。")
        # A regular data split gives idle workers an empty list. Overlap the
        # exploration input instead. Each worker still proposes a distinct slot.
        return [WorkUnit(worker=i, keys=[keys[(i + round_index) % len(keys)]])
                for i in range(n_workers)]


def retain_measurement(node, event, design):
    """Keep the evaluator's raw units. Normalized scores can be clipped."""
    if design.get("testGate"):
        return
    if event["type"] == "seeded":
        key = "probeValue"
        value = (design.get("probe") or {}).get("value")
    else:
        key = "gateValue"
        value = (event.get("rawCriteria") or {}).get(design["metric"])
    if type(value) in (int, float) and math.isfinite(value):
        node[key] = value


def writer_goal(d):
    """The generated contract is for human review and may describe the oracle."""
    goal = d["objective"]
    contract = (d.get("draft") or {}).get("contract")
    if isinstance(contract, str) and contract:
        goal = goal.removesuffix("\n" + contract)
    return goal


def unscored_sources(events, nodes, store, rid):
    """Copy rejected programs before the engine deletes its temporary store.

    Keep these separate from scored nodes, exports and model-facing results.
    A missing or mismatched source must remain visibly unavailable.
    """
    result = []
    for record in events:
        event = record["event"]
        if event["type"] != "expanded" or event.get("nodeIndex") in nodes:
            continue
        digest = event.get("codeHash")
        if not isinstance(digest, str) or not re.fullmatch(r"(?:sha256:)?[0-9a-f]{64}", digest):
            continue
        sha = digest.removeprefix("sha256:")
        entry = dict(index=event["nodeIndex"], parent=event.get("parentIndex"), sha=sha)
        try:
            source = store.get(rid, digest)
        except (OSError, UnicodeError):
            source = None
        if source and source.strip() and lab.digest(source) == sha:
            entry["text"] = source
        result.append(entry)
    return result


def run(d, data, generate, publish, cancel):
    from .sciencediscovery_evolve.engine import RunSpec
    from . import engines
    from .sciencediscovery_evolve.candidates import CandidateStore

    baseline, script, *choices = data
    check_imports(d, baseline)
    if bool(choices) != bool(d.get("local")):
        raise ExperimentError("候选来源和已确认的清单不一致。")
    workers = parallelism(d["rounds"], d.get("workers", 1))
    if choices and len(choices) != d["rounds"]:
        raise ExperimentError("候选数与已确认的预算不符。")
    mode = "sync" if workers > 1 else "serial"
    rid = uuid.uuid4().hex
    scorecard = card(d, script)
    rejected = {}
    rejection_lock = threading.Lock()

    def on_import_rejected(code, reason):
        digest = lab.digest(code)
        with rejection_lock:
            rejected[digest] = dict(sha=digest, reason=reason)

    spec = RunSpec(
        on_import_rejected=on_import_rejected,
        search_id=rid,
        algorithm=d["algorithm"],
        expansions=d["rounds"],
        scorecard=scorecard,
        scorecard_hash=scorecard["hash"],
        statement=writer_goal(d),
        baseline_code=baseline,
        llm_url="local:writer",
        llm_token="writer",
        options={"mode": mode, "probed_script": True, "rotate_rollouts": workers > 4},
        workers=workers,
        sandbox=capability(),
        script="" if d.get("dataset") or d.get("testGate") else script,
        candidate_timeout_seconds=8,
    )
    from .sciencediscovery_evolve.cancellation import StopGate, BUDGET

    class Gate(StopGate):
        # The engine may ignore a budget stop during bounded final evaluation.
        # An explicit user stop still interrupts that evaluation.
        def __call__(self):
            return cancel.is_set() or super().__call__()

        def is_set(self):
            return cancel.is_set() or super().is_set()

    gate = Gate()
    count = 0
    allocation = threading.Lock()
    oversized = 0

    def factory(spec, sink, stop):
        def mutate(prompt, *args, **kwargs):
            nonlocal count, oversized
            with allocation:
                if gate.cause == BUDGET and not cancel.is_set():
                    if len(args) >= 3:
                        args[2](gate.reason)
                    return ""
                if gate() or count >= d["rounds"]:
                    raise InterruptedError
                slot = count
                count += 1
            if choices:
                return "```python\n" + choices[slot] + "\n```"
            instruction = (
                "SD_PROGRAM 每次只尝试一种改进，优先保留父候选中有效的部分。"
                "直接返回完整、简洁的 Python 代码块，保留接口，不附推导或方案比较。"
                "不得改变评估器、访问外部资源或读写文件。保留基线的公开接口。"
                "独立实现算法，不得查看或调用评分代码、读取参考答案或针对测试样本硬编码。"
            )
            if d.get("dataset"):
                instruction = ("SD_PROGRAM 只返回完整 Python 代码块。实现 train_and_predict(train_path, test_path)，"
                               "只读这两份 CSV，以训练集的 " + d["dataset"]["targetColumn"] +
                               " 为目标。测试表不含目标列，按行返回等长的有限数值预测列表。禁止联网和访问其他文件。")
            instruction += "完整源码不得超过 12000 个 UTF-8 字节，只返回一个 Python 代码块。" + import_label(d)
            if d.get("concise_retry"):
                instruction += (
                    "上次输出被截断。本轮仅对父候选作一个小改动，保留全部必要接口。"
                    "不展开推导或穷举，只返回完整可运行代码，不附解释。"
                )
            try:
                return program_reply(generate(prompt, instruction))
            except OversizedCandidate:
                # Return no program to the engine, never a partial or replacement candidate.
                with allocation:
                    oversized += 1
                return ""
            except BudgetExhausted:
                with allocation:
                    count -= 1
                    gate.stop(cause=BUDGET)
                if len(args) >= 3:
                    args[2](gate.reason)
                return ""

        return mutate

    engine = engines.load(d["algorithm"])
    nodes = {}
    end = {}
    events = []
    failure = None
    with tempfile.TemporaryDirectory(prefix="sd-run-") as tmp:
        store = CandidateStore(Path(tmp))
        test_slots = script_slots(d, "test")
        if d.get("testGate"):
            from dataclasses import replace
            from . import gates
            root = Path(tmp) / "suite"
            gates.stage(root, d, baseline, script)
            spec = replace(spec, workspace_dir=str(root))
        if d.get("dataset"):
            from dataclasses import replace
            from . import datasets
            root = Path(tmp) / "dataset"
            datasets.stage(root, d, script)
            spec = replace(spec, dataset_dir=str(root))
            test_slots = datasets.indices(d["dataset"]["split"], "test")

        def emit(e):
            nonlocal failure
            k = e["type"]
            # Persist only structured engine observations. Logs and evaluator text
            # are untrusted, and must not be forwarded to other sessions or a model.
            if k in ("seeded", "expanded", "evaluated", "merged", "search_finished"):
                keys = ("type", "nodeIndex", "parentIndex", "baselineScore", "codeHash",
                        "valid", "score", "gateScore", "rolloutScore", "accepted", "status",
                        "bestNodeIndex", "bestTestScore", "candidates", "stopReason", "expansionsPlanned")
                events.append({"event": {key: e[key] for key in keys if key in e}})
            n = e.get("nodeIndex")
            if k == "log":
                # SD's OpenEvolve engine catches ScriptError and emits a warning.
                # Never surface the free-form log tail to users or to the model.
                prefix = "the search was ended by an error: ScriptError: "
                message = e.get("message") or ""
                if message.startswith(prefix):
                    failure = evaluator_problem(message[len(prefix):])
            elif k == "search_finished":
                end.update(e)
            elif k in ("seeded", "expanded") and e.get("valid", True):
                code = baseline if k == "seeded" else store.get(rid, e["codeHash"])
                val = e.get("score", e.get("baselineScore"))
                if not code or val is None or not math.isfinite(val):
                    return
                nodes[n] = dict(
                    index=n,
                    parent=e.get("parentIndex"),
                    text=code,
                    sha=lab.digest(code),
                    score=val,
                    accepted=n == 0,
                    provider="baseline" if not n else "project" if choices else "model",
                    label=d["files"][0] if not n else f"候选 {n}",
                )
                if k == "seeded":
                    retain_measurement(nodes[n], e, d)
                    publish(nodes[n])
            elif n in nodes and k == "evaluated":
                nodes[n].update(gate=e.get("gateScore"), rollout=e.get("rolloutScore"))
                retain_measurement(nodes[n], e, d)
                if n:
                    publish(nodes[n])
            elif n in nodes and k == "merged":
                nodes[n]["accepted"] = e.get("accepted", False)

        from .sciencediscovery_evolve.script_domain import ScriptError
        try:
            engine(store_root=Path(tmp), completion_factory=factory).run(
                spec, emit, gate
            )
        except ScriptError as exc:
            failure = evaluator_problem(str(exc))
        unscored = unscored_sources(events, nodes, store, rid)
    chosen = end.get("bestNodeIndex")
    if cancel.is_set():
        raise InterruptedError
    if failure and end.get("status") != "succeeded":
        stage = f"第 {count} 次扩展中断" if count else "基线评估中断"
        raise ExperimentError(f"{stage}。{failure}")
    if oversized and len(nodes) <= 1:
        raise ExperimentError(f"未得到可计分的新候选。其中 {oversized} 份回复超过 12,000 字节，请简化实现后重试。")
    if rejected and len(nodes) <= 1:
        raise ExperimentError("未得到可计分的新候选。导入检查未通过 · " + next(iter(rejected.values()))["reason"] + "。请调整候选后重试。")
    exhausted = gate.cause == BUDGET
    if exhausted and len({n["text"].strip() for n in nodes.values()}) < 2:
        raise ExperimentError("剩余预算不足一次完整生成，且没有可独立测试的新候选。")
    if (
        (end.get("status") != "succeeded" and not (exhausted and end.get("status") == "stopped"))
        or chosen not in nodes
        or len({n["text"].strip() for n in nodes.values()}) < 2
    ):
        raise ExperimentError("没有可用的搜索结果，请检查候选接口、依赖和评估器。")
    extra = {}
    if d.get("testGate"):
        pair = gates.verify(d, baseline, script, nodes, chosen, cancel.is_set)
        extra.update(testGate=d["testGate"], gateCheck=pair)
    if not extra and not test_slots:
        # With zero holdout shards report a second gate measurement, never a test score.
        extra["gateCheck"] = [measure(d, nodes[n]["text"], script, script_slots(d, "gate"),
                                      cancel.is_set) for n in (0, chosen)]
    for n in ([] if extra else dict.fromkeys([0, chosen])):
        try:
            nodes[n]["test"] = measure(d, nodes[n]["text"], script, test_slots, cancel.is_set)
        except ExperimentError as exc:
            stage = "基线" if not n else f"优选 #{n}"
            raise ExperimentError(f"{stage} 独立测试失败。{exc}") from None
    return dict(
        **import_rules(d),
        **({"importRejections": [rejected[key] for key in sorted(rejected)]} if rejected else {}),
        **({"oversizedReplies": oversized} if oversized else {}),
        # Expansions the provider refused (HTTP 422): the slot was paid for and
        # produced no candidate. Carried so the card can say the score rests on
        # fewer attempts, instead of only showing "未计分" without a reason.
        **({"dropped": end["droppedExpansions"]} if end.get("droppedExpansions") else {}),
        **split_rules(d), engineEvents=events,
        **({"unscoredSources": unscored} if unscored else {}),
        searchStatus="budget_exhausted" if exhausted else end["status"],
        attempts=count, workers=workers, executionMode=mode,
        id=rid,
        method="puct" if d["algorithm"] == "puct" else "open",
        scorecard=scorecard["hash"],
        objective=d["objective"],
        model=d["model"],
        calls=0 if choices else count,
        provider="project" if choices else "model",
        winner=chosen,
        nodes=list(nodes.values()),
        stop="budget_exhausted" if exhausted else end.get("stopReason", ""),
        origin=0,
        metric=d["metric"],
        direction=d["direction"],
        test=[nodes[0]["test"], nodes[chosen]["test"]] if "test" in nodes[0] else None,
        **extra,
        files=dict(zip([d["input"], *d["files"]], d["hashes"])),
        link=d.get("link"),
        rubric=describe_metric(d),
        **({"dataset": d["dataset"]} if d.get("dataset") else {}),
    )


def describe_metric(d):
    if d.get("testGate"):
        return f"测试通过率 · {d['testGate']['testCmd'][0]} · {d['probe']['cases']['count']} 项"
    if d.get("dataset"):
        info = d["dataset"]
        return (f"{d['metric']} · {d['direction']} · 预测 {info['targetColumn']} · "
                f"{info['rows']} 行 · 种子 {info['split']['seed']}")
    return d["metric"] + " · " + d["direction"] + " · " + str(d["bounds"])
