"""Call WorkSwarm-managed MCP tools. Provider credentials never enter MCP."""

import asyncio, base64, json, os, secrets, time
from contextlib import asynccontextmanager
from . import setup_sd, programs, assist, engines


async def call(rpc, tool, **args):
    r = await rpc(
        "mcp_app.call_tool", dict(server="sdresearch", tool=tool, arguments=args)
    )
    data = r.get("structuredContent")
    if r.get("isError") or not isinstance(data, dict):
        raise programs.ExperimentError(
            "科研 MCP 调用失败 · " + tool + "。请检查扩展版本、连接和运行依赖。"
        )
    if data.get("error") and not (tool == "task_step" and data.get("status") == "failed"):
        raise programs.ExperimentError(data["error"])
    return data


async def require_service(rpc):
    if not await setup_sd.ready_server(rpc, "sdresearch"):
        raise programs.ExperimentError("请在 WorkSwarm 的 MCP 管理中连接 sdresearch。")


current_session = setup_sd.fresh_research


async def compatible(rpc, algorithm):
    info = await call(rpc, "engine_status", algorithm=algorithm)
    return (
        info.get("version") == engines.VERSION
        and info.get("ready") is True
        and info.get("algorithm") == algorithm
    )


_numerical_status = ""
_numerical_task = None


def numerical_status():
    from . import runtime_env
    env = runtime_env.selected_dataset(setup_sd.STATE_DIR)
    label = "手动安装" if env == runtime_env.manual_directory(setup_sd.STATE_DIR) else "自动安装"
    if runtime_env.BUNDLE:
        label = "插件内置 Python 3.12"
    if _numerical_task and not _numerical_task.done():
        return "正在检查依赖，首次安装可能需要几分钟。", True
    if _numerical_status:
        return _numerical_status, False
    if runtime_env.BUNDLE:
        if (env / ".verified").is_file():
            return label + " · 数值环境已通过首次自检。", False
        return "启用插件后，自动离线解压并检查实验依赖。", False
    if (env / ".verified").is_file():
        return f"{label} · 已有环境，可重新检查。", False
    return "首次验证数据集时自动安装，也可以提前安装。", False


async def prepare_numerical():
    from . import runtime_env
    global _numerical_status
    try:
        exe = await asyncio.to_thread(runtime_env.prepare_dataset, setup_sd.STATE_DIR)
    except Exception as exc:
        _numerical_status = runtime_env.explain(exc)
        raise programs.ExperimentError("数据集环境：" + _numerical_status) from exc
    label = "手动安装" if exe.parent.parent == runtime_env.manual_directory(setup_sd.STATE_DIR) else "自动安装"
    if runtime_env.BUNDLE:
        label = "插件内置 Python 3.12"
    _numerical_status = label + " · 数值依赖与引擎导入自检通过。"
    return exe


async def check_numerical(refresh):
    """Keep beta1's render permission alive until the final update."""
    global _numerical_task
    if _numerical_task and not _numerical_task.done():
        return
    _numerical_task = asyncio.current_task()
    try:
        await refresh()
        await prepare_numerical()
    except programs.ExperimentError:
        pass  # numerical_status provides the sanitized result.
    finally:
        _numerical_task = None
    await refresh()


SINGLE_CALLS = frozenset({"memory_graph", "python_run", "evolve_probe"})


@asynccontextmanager
async def transport(kind, payload):
    async with setup_sd.local_gateway() as host:
        async with verified_channel(host, kind, payload) as channel:
            yield channel


@asynccontextmanager
async def verified_channel(host, kind, payload):
    """Select the worker before writing any data. Never replay a submission."""
    if kind not in SINGLE_CALLS and kind not in ("evolve_run", "idea_tree_run"):
        raise programs.ExperimentError("不支持的科研任务。")
    await require_service(host)
    tools = (await host("mcp_app.list_tools", dict(server="sdresearch")))["tools"]
    names = {tool["name"] for tool in tools}
    required = {kind}
    if kind not in SINGLE_CALLS:
        required.add("task_step")
    algorithm = (
        payload["plan"]["algorithm"] if kind == "evolve_run"
        else "idea-tree" if kind == "idea_tree_run"
        else "runtime"
    )
    plan = payload.get("plan", {})
    if kind in ("evolve_probe", "evolve_run") and plan.get("dataset"):
        # Provision before submitting a ticket. The basic MCP environment and
        # WorkSwarm stay usable even if no compatible numerical wheels exist.
        exe = await prepare_numerical()
        await require_service(host)
        async with current_session(executable=str(exe)) as fresh:
            if not await compatible(fresh, algorithm):
                raise programs.ExperimentError("实验计算环境未就绪。")
            await require_service(host)
            yield fresh
        return
    # Older workers know only PUCT and OpenEvolve. Check identity before
    # sending any probe they may not implement.
    probe = "puct" if algorithm in ("idea-tree", "runtime") else algorithm
    if "engine_status" in names:
        status = await host("mcp_app.call_tool", dict(
            server="sdresearch", tool="engine_status", arguments={"algorithm": probe},
        ))
        info = status.get("structuredContent") or {}
        if info.get("version") == engines.VERSION:
            if not required.issubset(names):
                raise programs.ExperimentError("当前科研服务缺少所需工具，请重新自检。")
            if probe != algorithm:
                if not await compatible(host, algorithm):
                    raise programs.ExperimentError("当前科研服务未就绪，请重新自检。")
            elif status.get("isError") or info.get("error") or not (
                info.get("ready") is True and info.get("algorithm") == algorithm
            ):
                raise programs.ExperimentError(info.get("error") or "科研引擎自检失败。")
            yield host
            return
    # Host updates can leave an older same-name stdio worker connected.
    # Do not disconnect unrelated sessions or override a host disable.
    await require_service(host)
    async with current_session() as fresh:
        if not await compatible(fresh, algorithm):
            raise programs.ExperimentError(
                "SD 引擎版本不匹配，请重新安装插件并重启 WorkSwarm。"
            )
        await require_service(host)
        yield fresh


def stamp_result(rpc, result):
    """Record the connection we actually used. Never infer it from model output."""
    if not isinstance(result, dict) or result.get("runtimeVersion") != engines.VERSION:
        raise programs.ExperimentError("科研进程版本已变更，未采用返回值。请核对记录后重新自检。")
    channel = getattr(rpc, "sd_channel", None)
    result["runtimeChannel"] = channel if channel in ("numerical", "current") else "host"


def runtime_label(result):
    name = {"host": "宿主直连", "current": "插件独立连接", "numerical": "实验计算环境"}.get(
        result.get("runtimeChannel")
    )
    return "sdresearch " + result["runtimeVersion"] + (" · " + name if name else "")


async def submit(rpc, kind, payload):
    root = setup_sd.STATE_DIR / "jobs" / engines.VERSION
    root.mkdir(exist_ok=True, parents=True, mode=0o700)
    for old in root.glob("?" * 48):
        try:
            if old.is_file() and old.stat().st_mtime < time.time() - 180:
                old.unlink(missing_ok=True)
        except OSError:
            pass
    ticket = secrets.token_hex(24)
    path = root / ticket
    raw = json.dumps(
        dict(payload=payload, kind=kind, version=engines.VERSION, expires=time.time() + 55),
        ensure_ascii=False,
        allow_nan=False,
    ).encode()
    if len(raw) > 8 * 1024**2:
        raise programs.ExperimentError("本次数据超过 8 MB，请缩小实验或图谱范围。")
    try:
        with os.fdopen(
            os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
        ) as file:
            file.write(raw)
        result = await call(rpc, kind, ticket=ticket)
        stamp_result(rpc, result)
        return result
    finally:
        path.unlink(missing_ok=True)


async def one(kind, payload):
    if kind not in SINGLE_CALLS:
        raise programs.ExperimentError("该任务需要持续的 MCP 会话。")
    async with transport(kind, payload) as rpc:
        return await submit(rpc, kind, payload)


def model_failure(exc, timeout=120):
    # Raw provider errors may contain the API key, prompt or server response.
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        code = getattr(exc, "status_code", None)
        if code is None:
            code = getattr(getattr(exc, "response", None), "status_code", None)
        if code in (401, 403):
            return "模型鉴权失败，请核对 WorkSwarm 中的密钥和模型访问权限。"
        if code == 402:
            return "模型服务返回 HTTP 402，请核对账户余额或计费权限，也可切换模型后重新验证。"
        if code == 524:
            return "模型网关等待上游超时（HTTP 524）。本次没有自动重发，请检查服务状态或换用更快的模型。"
        if code == 429:
            return "模型服务返回 429，请检查限流或额度，稍后再试。"
        if isinstance(code, int) and 400 <= code <= 599:
            return f"模型服务返回 HTTP {code}，请核对模型配置与服务状态。"
        if isinstance(exc, TimeoutError) or "Timeout" in type(exc).__name__:
            return f"等待模型回复超时（单次上限 {timeout} 秒）。请检查模型延迟，或换用响应更快的模型。"
        if isinstance(exc, ConnectionError) or "Connect" in type(exc).__name__:
            return "无法连接模型服务，请检查模型地址和网络。"
        exc = exc.__cause__ or exc.__context__
    return "会话模型请求失败，请在 WorkSwarm 中验证该模型的连接和配置。"


async def stream_answer(model, msgs):
    """Keep long requests streaming across idle gateways. Only accept final code."""
    from contextlib import aclosing
    from types import SimpleNamespace

    pieces = []
    size = 0
    finish = usage = None
    async with aclosing(model.stream(msgs)) as stream:
        async for part in stream:
            meta = getattr(part, "usage_metadata", None)
            if meta is not None:
                usage = meta
            # The SDK emits "null" on intermediate and trailing usage frames.
            reason = getattr(part, "finish_reason", None)
            if reason not in (None, "", "null"):
                if reason in ("length", "max_tokens"):
                    raise programs.ExperimentError("模型达到输出上限，未采用截断的回复。请简化任务或切换模型。")
                if reason not in ("stop", "end_turn"):
                    raise programs.ExperimentError("模型未正常结束，已丢弃不完整的候选。")
                finish = reason
            text = getattr(part, "content", None)
            if isinstance(text, str) and text:
                size += len(text.encode())
                # Drain to the finish and usage frames even for a rejected program.
                if size <= programs.MAX_PROGRAM_REPLY:
                    pieces.append(text)
                else:
                    pieces.clear()
    if not finish:
        raise programs.ExperimentError("未收到模型结束标记，未采用流式回复。请检查连接或恢复标准预算。")
    return SimpleNamespace(content="".join(pieces), usage_metadata=usage, finish_reason=finish,
                           oversized=size > programs.MAX_PROGRAM_REPLY)


async def model_answer(model, msgs, timeout=120, *, streaming=False):
    if model is None:
        raise programs.ExperimentError("本次任务没有获得模型调用授权。")
    try:
        reply = stream_answer(model, msgs) if streaming else model.invoke(msgs)
        result = await asyncio.wait_for(reply, timeout)
    except programs.ExperimentError:
        raise
    except Exception as exc:
        raise programs.ExperimentError(model_failure(exc, timeout)) from None
    if getattr(result, "finish_reason", None) in ("length", "max_tokens"):
        raise programs.ExperimentError(
            "模型达到输出上限，未采用截断的回复。请降低推理强度、简化任务或切换模型后重试。"
        )
    content = getattr(result, "content", None)
    oversized = streaming and getattr(result, "oversized", False)
    if not oversized and (not isinstance(content, str) or not content.strip()):
        raise programs.ExperimentError("模型未返回可用正文，请检查输出长度与推理设置。")
    usage = getattr(result, "usage_metadata", None)
    # WorkSwarm returns a Pydantic UsageMetadata. Some adapters return a dict.
    tokens = (
        usage.get("total_tokens")
        if isinstance(usage, dict)
        else getattr(usage, "total_tokens", None)
    )
    if type(tokens) is not int or tokens <= 0:
        tokens = None
    if oversized:
        return dict(oversized=True, tokens=tokens)
    return dict(content=content, tokens=tokens)


async def run(kind, payload, model, emit, stop):
    try:
        return await run_job(kind, payload, model, emit, stop)
    except programs.ExperimentError:
        raise
    except TimeoutError:
        raise programs.ExperimentError("等待 sdresearch 响应超时，请在工具与资源中重新自检。") from None
    except Exception as exc:
        # Import lazily so dependency checks and offline archive tools still work.
        try:
            from websockets.exceptions import ConnectionClosed
        except ImportError:
            ConnectionClosed = ConnectionError
        if isinstance(exc, (ConnectionClosed, ConnectionError)) and kind == "evolve_run":
            raise programs.SearchDisconnected(
                "与科研服务的连接已断开，未收到最终结果。请先核对服务状态。"
            ) from None
        if isinstance(exc, (OSError, ValueError, KeyError, ImportError)):
            raise programs.ExperimentError(
                f"sdresearch 通信异常（{type(exc).__name__}），请在工具与资源中重新自检。"
            ) from None
        raise


async def run_job(kind, payload, model, emit, stop):
    # The replay budget bar needs the span the run actually took (K3). The
    # clock starts at submission and stops at the final result.
    import time

    started = time.monotonic()
    async with transport(kind, payload) as rpc:
        key = (await submit(rpc, kind, payload))["job"]
        replies = {}
        finished = False
        calls = 0

        plan = payload.get("plan", {})
        track = kind == "evolve_run" and plan.get("kind") == "program" and not plan.get("local")
        limits = programs.budget(plan)
        accounted = 0
        reported = 0
        exhausted = False
        reservation = None
        workers = plan.get("workers", 1) if track else 1
        peak = 0

        async def answer(ref, msgs):
            reply = await model_answer(
                model, msgs, limits["modelTimeoutSeconds"],
                streaming=track and plan.get("extended") is True,
            )
            if track and "content" in reply:
                try:
                    programs.program_reply(reply["content"])
                except programs.OversizedCandidate:
                    reply = dict(oversized=True, tokens=reply.get("tokens"))
            return ref, reply

        try:
            while True:
                out = await call(
                    rpc, "task_step", job=key, replies=replies, cancel=stop.is_set()
                )
                if out.get("status") == "done":
                    finished = True
                    final = out.get("result")
                    if kind == "idea_tree_run" and isinstance(final, dict):
                        final = final.get("record")
                    stamp_result(rpc, final)
                for record in out.get("progress", []):
                    await emit(record)
                if out["status"] == "failed":
                    finished = True
                    raise programs.ExperimentError(out.get("error") or "科研任务未完成。")
                if out["status"] == "done":
                    if track:
                        if exhausted and out["result"].get("stop") != "budget_exhausted":
                            raise programs.ExperimentError("剩余预算不足，科研服务未确认预算停止状态。")
                        out["result"].update(modelTokens=reported, budget=limits)
                        out["result"]["elapsedSeconds"] = round(time.monotonic() - started, 1)
                        if reservation is not None:
                            out["result"]["blockedReservation"] = reservation
                        if workers > 1:
                            out["result"]["peakRequestBatch"] = peak
                    return out["result"]
                asks = out.get("requests", {})
                calls += len(asks)
                cap = (
                    48
                    if kind == "idea_tree_run"
                    else 40 - sum(row["calls"] for row in plan.get("priorProbes", []))
                    if payload["plan"]["kind"] == "text"
                    else payload["plan"]["rounds"]
                )
                if calls > cap:
                    raise programs.ExperimentError(f"本轮已达 {cap} 次模型请求上限，未提交额外请求。")
                replies = {}
                if asks and not stop.is_set():
                    if kind == "evolve_run" and plan.get("kind") == "text":
                        await emit(dict(requestPhase="blind", requestNumber=calls))
                        if stop.is_set():
                            continue
                    if track:
                        # Reserve a full output before another request. Unknown usage
                        # consumes the reservation but must never become a measurement.
                        # Even if MCP splits one wave across polls, reserve all
                        # remaining parallel slots before launching its first call.
                        slots = max(len(asks), workers - (calls - len(asks)) % workers)
                        if exhausted or accounted + slots * limits["maxTokensPerCall"] > limits["maxTokens"]:
                            # Return a typed refusal via the existing pending request.
                            # Only the engine can select and test the best scored node.
                            if not exhausted:
                                reservation = dict(
                                    slots=slots,
                                    perCall=limits["maxTokensPerCall"],
                                    required=slots * limits["maxTokensPerCall"],
                                    remaining=max(0, limits["maxTokens"] - accounted),
                                )
                            exhausted = True
                            replies = {k: {"budgetExhausted": True} for k in asks}
                            continue
                        peak = max(peak, len(asks))
                        batch = {"batchSize": len(asks)} if len(asks) > 1 else {}
                        await emit(dict(requestPhase="model", requestNumber=calls, **batch))
                        if stop.is_set():
                            continue
                    tasks = [asyncio.create_task(answer(k, v)) for k, v in asks.items()]
                    try:
                        while not stop.is_set() and not all(t.done() for t in tasks):
                            await asyncio.wait(
                                tasks, timeout=0.18, return_when=asyncio.ALL_COMPLETED
                            )
                        if not stop.is_set():
                            replies = dict(await asyncio.gather(*tasks))
                            if track and not stop.is_set():
                                for reply in replies.values():
                                    used = reply.get("tokens")
                                    accounted += used or limits["maxTokensPerCall"]
                                    reported = reported + used if reported is not None and used else None
                                await emit(dict(requestPhase="returned", requestNumber=calls,
                                                modelTokens=reported, **batch))
                    finally:
                        for task in tasks:
                            if not task.done():
                                task.cancel()
                        await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            if not finished:
                try:
                    await call(rpc, "task_step", job=key, cancel=True)
                except Exception:
                    pass


class BlindModels:
    """Only trusted system instructions select a role, never user text."""
    def __init__(self, writer, judge):
        self.writer, self.judge = writer, judge

    async def invoke(self, messages):
        if (not isinstance(messages, list) or len(messages) != 2
                or messages[0].get("role") != "system" or messages[1].get("role") != "user"):
            raise programs.ExperimentError("盲评请求格式不正确，已停止。")
        system = messages[0].get("content", "")
        if system.startswith("SD_JUDGE "):
            return await self.judge.invoke(messages)
        if system.startswith("SD_MUTATE "):
            return await self.writer.invoke(messages)
        raise programs.ExperimentError("盲评请求缺少角色，已停止。")


async def evolve(plan, blocks, notify, cancel):
    if plan["kind"] == "codec":
        blocks = [base64.b64encode(b).decode() for b in blocks]
    model = None
    if not plan.get("local"):
        model = assist.configured_model(plan["model"], **programs.model_options(plan))
    if plan["kind"] == "text":
        if plan.get("judgeBlocked") or model is None:
            raise programs.ExperimentError("盲评尚未完成模型配置。")
        route = plan.get("judgeRoute")
        if route:
            try:
                reviewer = assist.configured_model(route["name"], judge=route)
            except Exception:
                raise programs.ExperimentError("评审模型已变更或不可用，未改用写作模型。请重新选择。") from None
            model = BlindModels(model, reviewer)
    job = await run("evolve_run", dict(plan=plan, blocks=blocks), model, notify, cancel)
    job["service"] = "sdresearch.evolve_run"
    return job


async def tree(r, model, notify, stop):
    async def emit(info):
        if notify:
            notify(
                info.get("checkpoint") or dict(phase=info["phase"], nodes=[None] * info["nodes"]), info["calls"]
            )

    out = await run("idea_tree_run", dict(record=r), model, emit, stop)
    r.clear()
    r.update(out["record"])
    return out["calls"]
