"""One-way import via public WorkSwarm methods, on first activation or explicit repair."""

import asyncio, json, os, uuid, re, sys, hashlib, logging
from pathlib import Path
from . import runtime_env
import time


from contextlib import asynccontextmanager


@asynccontextmanager
async def local_gateway():
    path = (os.environ.get("WEB_PATH") or "/ws").lstrip("/")
    port = int(os.environ.get("WEB_PORT") or "19000")
    if not re.fullmatch(r"[a-zA-Z0-9_/-]+", path) or not 1 <= port <= 65535:
        raise ValueError("Invalid local gateway")
    options = dict(open_timeout=4, close_timeout=1, max_size=16 * 1024**2)
    import websockets
    from websockets.asyncio.client import connect

    if int(websockets.__version__.split(".")[0]) >= 15:
        options["proxy"] = None
    async with connect(f"ws://127.0.0.1:{port}/{path}", **options) as channel:

        async def rpc(method, params):
            key = str(uuid.uuid4())
            await channel.send(
                json.dumps(
                    dict(
                        id=key,
                        type="req",
                        method=method,
                        params=params,
                        is_stream=False,
                    )
                )
            )
            async with asyncio.timeout(28):
                async for msg in channel:
                    frame = json.loads(msg)
                    if frame.get("type") == "res" and frame.get("id") == key:
                        if not frame.get("ok"):
                            raise ValueError(method)
                        return frame.get("payload") or {}
            raise ConnectionError

        async with asyncio.timeout(4):
            if json.loads(await channel.recv()).get("event") != "connection.ack":
                raise ValueError("Gateway handshake")
        yield rpc


def skill_plan(directory, catalog):
    """Prefer host entries (even disabled ones), then existing legacy installs."""
    installed = {
        row["name"].casefold(): row for row in catalog
        if row.get("name") and row.get("installed") is not False
    }
    builtin = installed.get("workswarm-builtin") or {}
    capabilities = None
    if builtin.get("source") == "builtin" and builtin.get("path"):
        path = Path(builtin["path"])
        if path.name == "SKILL.md" and path.parent.name == "workswarm-builtin":
            capabilities = path.parent / "references" / "capabilities"
    for item in sorted(directory.iterdir()):
        if not (item / "SKILL.md").is_file() or not re.fullmatch("[a-z][a-z0-9-]*", item.name):
            continue
        name = item.name
        if name in installed:
            yield item, installed[name]
        elif capabilities and (capabilities / name / "SKILL.md").is_file():
            yield item, builtin
        else:
            yield item, installed.get("sd-" + name)


# The host keeps imported skills across plugin upgrades. Do not replace
# user-managed files or read paths reported by the host. Match the known,
# unmodified pre-208 workflow only after checking its installation origin.
_EVOLVE_PRE_208 = "6625e64c9bddfe1767ce572d0a629bda195bb00147e60946acc85bc48dbbda13"


_PRE_218 = {'evolve-design': '5e49afaedd33d5511168bf13055d3e9fad1bc733dbc320f74d67404e289b3853', 'idea-tree-team': '8d0213a1d565b71096f8504cfc545b97d0027061ea20a00c947d8361594ae6a5'}


# Skills bodies gained reference links in 0.9.249. Users running older
# packages (<= 0.9.248) keep native origin matching via these body hashes.
_PRE_249 = {'assessment-screening': '5972a40e66a00bba592c25b13ae7ffeb4a07ca1ddec4e380498cc1a7e575142f', 'code-engineer': '3c6d06ce98fd99a0408bcd1e34f31081f610bf538f771ed67f504fd15a63b39f', 'evolve-design': 'a00f55ed3d8b71f297eea6062fc131ed110b2ffba050aa2f9285bfe6a3fdce70', 'insight-aggregator': 'e53d310b7099ce0046da53a1a3bdd0a62d5978c6591595f7ea72ff07e6c5d8d8', 'science-research-team': '032a49e2d87322493f91b5e5457b12cf9f495b543dc5076cb663f3a7311218f4'}


def native_skill(name, info):
    """Match only the adapter we imported, including previous package versions."""
    if not re.fullmatch("[a-z][a-z0-9-]*", name) or not (
        info.get("name") == name and info.get("installed") is True
        and info.get("enabled") is True and info.get("source") == "local"
    ):
        return False
    try:
        # Never open a path returned by the host. Compare its origin and body
        # with the known shipped resource. An edited skill belongs to the user.
        relative = Path(info.get("origin") or "").relative_to(PACKAGE.parents[2])
        version, *parts = relative.parts
        if not re.fullmatch(r"0[.]9[.][0-9]+", version) or parts != [
            "plugins", "research", "resources", "skills", name
        ]:
            return False
        path = PACKAGE / "resources/skills" / name.removeprefix("sd-") / "SKILL.md"
        body = path.read_text(encoding="utf-8").split("---", 2)[-1].strip()
        installed = (info.get("content") or "").strip()
        if body and body == installed:
            return True
        if (name == "evolve-design" and 218 <= int(version.split(".")[-1]) <= 220
                and hashlib.sha256(installed.encode("utf-8")).hexdigest() == "5696c1a63f23724081221314ecfd123780f6aaf8ee7eb4ee307e033e4100f1e5"):
            return True
        if int(version.split(".")[-1]) <= 217 and _PRE_218.get(name) == hashlib.sha256(installed.encode("utf-8")).hexdigest():
            return True
        if int(version.split(".")[-1]) <= 248 and _PRE_249.get(name) == hashlib.sha256(installed.encode("utf-8")).hexdigest():
            return True
        return (name == "evolve-design" and 80 <= int(version.split(".")[-1]) <= 207
                and hashlib.sha256(installed.encode("utf-8")).hexdigest() == _EVOLVE_PRE_208)
    except (OSError, ValueError, TypeError, AttributeError):
        return False


async def host_selection(names):
    """Let WorkSwarm handle ambiguous selections without creating an SD run."""
    try:
        async with asyncio.timeout(2), local_gateway() as rpc:
            for name in names:
                if not native_skill(name, await rpc("skills.get", {"name": name})):
                    return True
    except Exception:
        return True
    return False


# Mirrors the original DEFAULT_DISABLED_BUNDLED_SKILL_IDS
# (bundled-skills.ts:26-28): imported but disabled on first install. Existing
# or reused entries are never touched (user choices are preserved).
DISABLED_BY_DEFAULT = ("creative-material-design", "assessment-screening", "insight-aggregator")


async def import_skills(rpc, directory, catalog, results):
    reused = results["reused"] = {}
    disabled = results["disabledSkills"] = []
    disabled_by_default = results.setdefault("disabledByDefault", [])
    for item, existing in skill_plan(directory, catalog):
        if existing:
            results["skipped"].append(item.name)
            reused[item.name] = existing["name"]
            if existing.get("enabled") is False:
                disabled.append(item.name)
            continue
        try:
            reply = await rpc(
                "skills.import_local", dict(path=str(item.resolve()), force=False)
            )
            if not reply.get("success"):
                results["failed"].append(item.name)
                continue
            results["skills"].append(item.name)
            if item.name in DISABLED_BY_DEFAULT:
                try:
                    toggle = await rpc(
                        "skills.toggle", dict(name=item.name, enabled=False)
                    )
                except ValueError:
                    toggle = {}
                if toggle.get("success"):
                    disabled_by_default.append(item.name)
                else:
                    results["failed"].append(item.name)
        except ValueError:
            results["failed"].append(item.name)


def expert_entry(templates, name):
    """Match stable host IDs, including uninstalled local drafts. Never match labels."""
    short = name.removeprefix("sd-")
    for candidate in (short, "sd-" + short):
        for row in templates:
            if row.get("id") == candidate:
                return row
    return None


def expert_status(rows, names):
    """Describe only this package's resources, resolving host overrides first."""
    installed, pending, missing = 0, [], []
    for name in names:
        item = expert_entry(rows, name)
        if not item:
            missing.append(name)
        elif item.get("installed") is True:
            installed += 1
        else:
            label = item.get("displayName")
            if isinstance(label, dict):
                label = label.get("zh") or label.get("en")
            pending.append(label[:60] if isinstance(label, str) and label else item["id"])
    return dict(installed=installed, pending=pending, missing=missing)


async def current_experts():
    try:
        async with asyncio.timeout(1.5), local_gateway() as rpc:
            rows = (await rpc("agent_templates.list", {"filter": "local"}))["templates"]
            names = sorted(p.name for p in (PACKAGE / "resources" / "experts").glob("sd-*"))
            return expert_status(rows, names)
    except Exception:
        # A gateway timeout should not hide the rest of the diagnostics.
        return None


async def import_experts(rpc, directory, results):
    templates = (await rpc("agent_templates.list", {"filter": "local"}))["templates"]
    reused = results["reusedExperts"] = {}
    drafts = results["expertDrafts"] = []
    for item in sorted(directory.glob("sd-*")):
        existing = expert_entry(templates, item.name)
        if existing:
            reused[item.name] = existing["id"]
            if existing.get("installed") is not True:
                drafts.append(existing["id"])
            results["skipped"].append(item.name)
            continue
        try:
            reply = await rpc(
                "agent_templates.import_local", {"path": str(item.resolve())}
            )
            if reply.get("id") != item.name:
                raise ValueError("id")
            if item.name in (
                "sd-assessment-screener",
                "sd-creative-material-design",
                "sd-insight-aggregator",
            ):
                results["inactive"].append(item.name)
                continue
            await rpc("agent_templates.install", {"id": item.name})
            results["experts"].append(item.name)
        except ValueError:
            results["failed"].append(item.name)


def source_fingerprint(tool):
    """Match the complete public contract, never infer compatibility from a label."""
    schema = {k: tool.get(k) for k in ("description", "inputSchema", "outputSchema")}
    return hashlib.sha256(json.dumps(schema, sort_keys=True).encode()).hexdigest()


def source_contracts():
    return json.loads((PACKAGE / "source-tools.json").read_text(encoding="utf-8"))


def source_args(names):
    return ["--host=" + ",".join(sorted(names))] if names else []


def filtered_sources(args):
    """Recognize only canonical exclusions produced for our source connector."""
    if len(args) == 2:
        return set()
    if len(args) != 3 or not isinstance(args[2], str):
        return None
    names = set(args[2].removeprefix("--host=").split(","))
    if source_args(names) != args[2:] or not names <= source_contracts().keys():
        return None
    return names


async def host_sources(rpc):
    """Inspect connected servers only. Never invoke, reconnect or authorize their tools."""
    contracts = source_contracts()
    used, retained = {}, set()
    items = (await rpc("mcp.list", dict(filter="local")))["items"]
    for entry in items:
        server = entry.get("name")
        if server == "sdsources":
            detail = (await rpc("mcp.show", dict(name=server)))["item"]
            retained = filtered_sources(detail.get("args") or []) or set()
            continue
        if (not server or server in {*SERVERS, SERVER} or entry.get("installed") is False
                or entry.get("connection_state") != "connected"):
            continue
        try:
            async with asyncio.timeout(4):
                detail = (await rpc("mcp.show", dict(name=server)))["item"]
                if (detail.get("enabled") is False or detail.get("connection_state") != "connected"
                        or not any(t["name"].replace("-", "_") in contracts
                                   for t in detail.get("tools", []))):
                    continue
                rows = (await rpc("mcp_app.list_tools", dict(server=server)))["tools"]
                for tool in rows:
                    name = tool["name"].replace("-", "_")
                    if name in contracts and source_fingerprint(tool) == contracts[name]:
                        used.setdefault(name, dict(server=server, tool=tool["name"]))
        except (ValueError, KeyError, TypeError, TimeoutError):
            continue
    # A connector going offline must not silently turn on a second implementation.
    return dict(used=used, unavailable=sorted(retained - used.keys()))


async def import_resources():
    base = PACKAGE / "resources"
    async with local_gateway() as rpc:
        catalog = (await rpc("skills.list", {"with_installed": True}))["skills"]
        results = {
            "skills": [],
            "experts": [],
            "skipped": [],
            "failed": [],
            "inactive": [],
            "disabledByDefault": [],
        }
        results["checks"] = {}
        for name in (*SERVERS, SERVER):
            key = "literature" if name == SERVER else name
            try:
                plan = None
                if name == "sdsources":
                    plan = results["hostSources"] = await host_sources(rpc)
                status = await connect_service(rpc, name, provision=True, plan=plan)
                results[key] = status
                if status == "connected" and plan:
                    results["checks"][name] = await source_health(rpc, plan)
                elif status == "connected":
                    results["checks"][name] = await health(rpc, name)
                elif status != "disabled":
                    results["failed"].append(name)
            except Exception as exc:
                results[key] = "failed"
                results["failed"].append(name)
                results["checks"][name] = (
                    exc.reason
                    if isinstance(exc, CheckFailed)
                    else "连接失败，请检查 MCP 管理中的启动命令"
                )
        await import_skills(rpc, base / "skills", catalog, results)
        await import_experts(rpc, base / "experts", results)
        return results


PACKAGE = Path(__file__).resolve().parent.parent / "research"
SERVER = "sdliterature"
# The host-managed sdsources connector owns the richer single-provider schemas.
SOURCE_SEARCHES = {"arxiv_search", "arxiv_get_paper", "pubmed_search", "europe_pmc_search"}
LITERATURE_SEARCHES = {"search", "search_all", "doi_lookup", "crossref_search", "openalex_search"}
TOOL = "mcp_" + SERVER + "_search"
SCRIPT = PACKAGE / "literature" / "server.py"
STATE_DIR = Path.home() / ".local" / "share" / "science.discovery.native"
STAMP = STATE_DIR / (
    "resources-"
    + hashlib.sha256(
        (str(PACKAGE) + str(os.getenv("WEB_PORT", "19000"))).encode()
    ).hexdigest()[:16]
    + ".json"
)
_tasks = set()


def python_command():
    if runtime_env.BUNDLE:
        env = runtime_env.bundled_directory(STATE_DIR)
        marker = env / ".verified"
        if not marker.is_file() or marker.is_symlink() or marker.read_text() != runtime_env.BUNDLE:
            raise CheckFailed("请等待插件内置环境自检完成。")
        return str(runtime_env.interpreter(env))
    env = runtime_env.directory(STATE_DIR, sys.executable)
    if (env / ".verified").is_file():
        return str(runtime_env.interpreter(env))
    return sys.executable


def spec():
    if not SCRIPT.is_file():
        raise FileNotFoundError("missing literature connector")
    # Stdio transports inherit a minimal environment. Forward only public TLS/proxy settings.
    env = {
        k: os.environ[k]
        for k in ("SSL_CERT_FILE", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY")
        if k in os.environ and not any(ch in os.environ[k] for ch in "@?#")
    }
    return dict(
        name=SERVER,
        command=python_command(),
        args=["-I", str(SCRIPT)],
        transport="stdio",
        enabled=True,
        env=env,
    )


def installed_entry(name, script):
    """Use stable launch paths only for actual versioned WorkSwarm packages."""
    if len(PACKAGE.parents) < 3:
        return script
    root = PACKAGE.parents[2]
    version = PACKAGE.parents[1].name
    if (root.name != "science.discovery.native"
            or PACKAGE != root / version / "plugins" / "research"
            or not re.fullmatch(r"0[.]9[.](?:0|[1-9][0-9]{0,4})", version)):
        return script
    key = hashlib.sha256(os.fsencode(root)).hexdigest()[:20]
    return STATE_DIR / "stdio-v1" / key / (name + ".py")


def bind_entry(name, script, entry, provision):
    if entry == script:
        return
    root = PACKAGE.parents[2]
    version = PACKAGE.parents[1].name
    marker = entry.with_suffix(".active")
    payload = version + " " + hashlib.sha256(script.read_bytes()).hexdigest()
    source = (f"PACKAGE_ROOT = {str(root)!r}\nSERVICE = {name!r}\n".encode()
              + (PACKAGE / "mcp_entry.py").read_bytes())
    if entry.parent.resolve() != entry.parent or entry.is_symlink() or marker.is_symlink():
        raise CheckFailed("科研 MCP 入口路径异常，请检查插件数据目录。")
    if not provision:
        if (not entry.is_file() or entry.read_bytes() != source
                or not marker.is_file() or marker.read_text(encoding="utf-8") != payload):
            raise CheckFailed("科研服务版本已变化，请在当前插件重新自检。")
        return
    with runtime_env.install_lock(STATE_DIR):
        entry.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if entry.exists() and entry.read_bytes() != source:
            raise CheckFailed("固定入口与插件不匹配，已保留原文件。")
        if marker.exists():
            old = marker.read_text(encoding="utf-8")
            if old == payload and entry.is_file():
                return
            parts = old.split()
            if (len(parts) != 2 or not re.fullmatch(r"0[.]9[.][0-9]{1,5}", parts[0])
                    or int(parts[0].split(".")[-1]) > int(version.split(".")[-1])):
                raise CheckFailed("已保留正在使用的科研服务版本。")
        for dest, content in ((entry, source), (marker, payload.encode())):
            if dest == entry and dest.exists():
                continue
            tmp = dest.with_suffix("." + uuid.uuid4().hex)
            try:
                with tmp.open("xb") as stream:
                    stream.write(content)
                tmp.replace(dest)
            finally:
                tmp.unlink(missing_ok=True)


def previous_runtime(command):
    if command == sys.executable:
        return True
    if not runtime_env.BUNDLE or not isinstance(command, str):
        return False
    exe = Path(command)
    env = exe.parent.parent
    # Only migrate an existing SD-managed interpreter, never a user-defined path.
    if exe != runtime_env.interpreter(env) or not command == str(exe):
        return False
    marker = env / ".verified"
    if not marker.is_file() or marker.is_symlink() or env.is_symlink() or env.parent.is_symlink():
        return False
    if env == runtime_env.directory(STATE_DIR, sys.executable):
        return True
    return (env.parent == STATE_DIR / "bundles" and bool(re.fullmatch("[a-f0-9]{64}", env.name))
            and marker.read_text() == env.name)


def matches(d):
    return (d.get("args") == ["-I", str(installed_entry(SERVER, SCRIPT))]
            and d.get("command") == python_command())


def owned_prior(details, script=None, *, update_filter=False):
    args = details.get("args") or []
    sources = script is not None and script.name == "sources_server.py"
    if (
        (filtered_sources(args) is None if sources else len(args) != 2)
        or args[0] != "-I"
        or (not previous_runtime(details.get("command")) and details.get("command") != python_command())
        or details.get("transport") != "stdio"
    ):
        return False
    script = script or SCRIPT
    if not isinstance(args[1], str) or len(SCRIPT.parents) < 5:
        return False
    package = SCRIPT.parents[4]
    try:
        old = Path(args[1]).relative_to(package).parts
        new = script.relative_to(package).parts
    except ValueError:
        return False
    return (
        package.name == "science.discovery.native"
        and len(old) > 1
        and old[1:] == new[1:]
        and all(re.fullmatch(r"0\.9\.(?:0|[1-9][0-9]{0,4})", v) for v in (old[0], new[0]))
        and (int(old[0].split(".")[-1]) < int(new[0].split(".")[-1])
             or (sources and update_filter and old == new))
        and details.get("enabled") is not False
        and not (
            set(details.get("env") or {})
            - {"SSL_CERT_FILE", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY"}
        )
    )


class LiteratureUnavailable(RuntimeError):
    """Report a connection problem separately from a provider failure."""


SERVERS = {"sdresearch": "runtime_server.py", "sdsources": "sources_server.py"}


class CheckFailed(ValueError):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


@asynccontextmanager
async def fresh_research(*, executable=None):
    """Only used after verifying WorkSwarm has enabled our exact script."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(
        command=executable or python_command(),
        args=["-I", str(PACKAGE / "runtime_server.py")],
        env={},
    )
    failure = None
    with open(os.devnull, "w") as err:
        async with stdio_client(params, errlog=err) as (reader, writer):
            async with ClientSession(reader, writer) as client:
                await client.initialize()

                async def rpc(method, args):
                    if (
                        method == "mcp_app.list_tools"
                        and args.get("server") == "sdresearch"
                    ):
                        return {
                            "tools": [
                                {"name": t.name}
                                for t in (await client.list_tools()).tools
                            ]
                        }
                    if method != "mcp_app.call_tool" or args["server"] != "sdresearch":
                        raise ValueError("Unexpected MCP endpoint")
                    result = await client.call_tool(args["tool"], args["arguments"])
                    return dict(
                        isError=result.isError,
                        structuredContent=result.structuredContent,
                    )

                rpc.sd_channel = "numerical" if executable else "current"
                try:
                    yield rpc
                except Exception as exc:
                    # Preserve the specific experiment error across anyio task groups.
                    failure = exc
    if failure is not None:
        raise failure


async def health(rpc, name):
    try:
        return await check_tools(rpc, name)
    except StaleWorker as stale:
        # Never disconnect another session's running job or retry a submission.
        if name != "sdresearch" or not await ready_server(rpc, name):
            raise
        async with fresh_research() as client:
            info = await check_tools(client, name)
        if not await ready_server(rpc, name):
            raise CheckFailed("科研服务已停用。")
        return (f"{stale.reason}，已切换到 {info}（插件独立连接）。"
                "旧版首次迁移可等任务结束后完全退出并重新打开 WorkSwarm，再点重新自检。")


class StaleWorker(CheckFailed):
    pass


async def check_tools(rpc, name):
    tools = (await rpc("mcp_app.list_tools", dict(server=name)))["tools"]
    names = {t["name"] for t in tools}
    required = {
        "sdresearch": {
            "engine_status",
            "evolve_run",
            "idea_tree_run",
            "task_step",
            "memory_graph",
            "python_run",
            "evolve_probe",
        },
        "sdliterature": LITERATURE_SEARCHES,
        "sdsources": SOURCE_SEARCHES,
    }
    if not required[name] <= names:
        if name != "sdresearch":
            raise CheckFailed("工具不完整，请检查版本并重连")
        if "engine_status" not in names:
            raise StaleWorker("宿主连接未提供版本信息")
    if name == "sdresearch":
        version = json.loads((PACKAGE / "manifest.json").read_text(encoding="utf-8"))[
            "package"
        ]["version"]
        for algorithm in ("puct", "openevolve", "idea-tree"):
            answer = await rpc(
                "mcp_app.call_tool",
                dict(
                    server=name,
                    tool="engine_status",
                    arguments={"algorithm": algorithm},
                ),
            )
            info = answer.get("structuredContent") or {}
            if info.get("version") != version:
                old = info.get("version")
                label = old if isinstance(old, str) and re.fullmatch(r"[0-9]{1,5}(?:[.][0-9]{1,5}){2}", old) else "版本未知"
                raise StaleWorker(f"宿主直连 {label}")
            if (
                answer.get("isError")
                or info.get("ready") is not True
                or info.get("algorithm") != algorithm
            ):
                raise CheckFailed(algorithm + " 自检未通过")
        if not required[name] <= names:
            raise CheckFailed("当前科研服务工具不完整，请重新自检。")
        route = "" if getattr(rpc, "sd_channel", None) else " · 宿主直连"
        return f"sdresearch {version}{route} · PUCT、OpenEvolve、研究树就绪"
    if name == SERVER and names & SOURCE_SEARCHES:
        return "宿主仍连接旧版文献服务，请完全退出并重启 WorkSwarm 去除重复工具。"
    return f"{len(names)} 个工具可用"


async def source_health(rpc, plan):
    used = plan["used"]
    expected = source_contracts().keys() - used.keys() - set(plan["unavailable"])
    if plan.get("covered"):
        return f"全部 {len(used)} 个工具沿用宿主"
    tools = (await rpc("mcp_app.list_tools", dict(server="sdsources")))["tools"]
    names = {t["name"] for t in tools}
    if names != expected:
        raise CheckFailed("工具清单未刷新，请完全退出并重启 WorkSwarm 后再自检。")
    if plan["unavailable"]:
        raise CheckFailed(f"原宿主的 {len(plan['unavailable'])} 个工具不可用，请检查对应连接。")
    if used:
        return f"补充 {len(names)} 个工具，沿用宿主 {len(used)} 个"
    return f"{len(names)} 个工具可用"


async def connect_service(rpc, name, *, provision, plan=None):
    path = SCRIPT if name == SERVER else PACKAGE / SERVERS[name]
    if not path.is_file():
        raise FileNotFoundError(name)
    entry = installed_entry(name, path)
    config = dict(spec(), name=name, args=["-I", str(entry)])
    if name == "sdresearch":
        config["env"] = {}
    if name == "sdsources" and plan:
        config["args"] += source_args(set(plan["used"]) | set(plan["unavailable"]))
    exists = next(
        (
            x
            for x in (await rpc("mcp.list", dict(filter="local")))["items"]
            if x.get("name") == name
        ),
        None,
    )
    if not exists:
        if name == "sdsources" and plan and plan["used"].keys() == source_contracts().keys():
            plan["covered"] = True
            return "connected"
        # Never race first-run installation by registering the unchecked host interpreter.
        if not provision and report().get("stage"):
            raise CheckFailed("请查看科研笔记中的后端自检，等待运行环境就绪。")
        if not provision and report().get("literature" if name == SERVER else name) in (
            "connected",
            "disabled",
        ):
            return "disabled"
        await asyncio.to_thread(bind_entry, name, path, entry, provision)
        await rpc("mcp.register_custom", config)
        result = await rpc("mcp.connect", dict(name=name))
        if result.get("type") != "connected":
            return "failed"
    current = (await rpc("mcp.show", dict(name=name)))["item"]
    if (
        current.get("enabled") is False
        or (exists and exists.get("enabled") is False)
        or current.get("connection_state") == "disabled"
    ):
        return "disabled"

    def matches_config(item):
        return all(item.get(k) == config[k] for k in ("args", "command", "transport"))

    if not matches_config(current):
        # Only migrate a known SD-owned path. Preserve hand-edited entries.
        switch = (
            previous_runtime(current.get("command"))
            and current.get("args") == config["args"]
            and current.get("transport") == "stdio"
            and (not current.get("env") or (runtime_env.BUNDLE and name != "sdresearch"
                 and set(current["env"]) <= {"SSL_CERT_FILE", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY"}))
        )
        filter_change = (name == "sdsources" and bool(plan)
                         and current.get("command") == config["command"]
                         and current.get("transport") == "stdio"
                         and (current.get("args") or [])[:2] == config["args"][:2]
                         and filtered_sources(current["args"]) is not None
                         and set(current.get("env") or {}) <= {"SSL_CERT_FILE", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY"})
        if not switch and not filter_change and not owned_prior(current, path, update_filter=bool(plan)):
            raise CheckFailed("同名 MCP 配置冲突，已保留原配置")
        if name == "sdresearch" and current.get("env"):
            return "disabled"
        if current.get("connection_state") != "connected" and not (
            provision and runtime_env.BUNDLE and switch and current.get("enabled") is True
            and current.get("connection_state") in ("failed", "disconnected")
        ):
            return "disabled"
        config["env"] = current.get("env") or {}
        await asyncio.to_thread(bind_entry, name, path, entry, provision)
        await rpc("command.mcp", dict(action="update", **config))
        current = (await rpc("mcp.show", dict(name=name)))["item"]
        if not matches_config(current):
            raise CheckFailed("更新启动路径失败")
    if current.get("enabled") is False or (name == "sdresearch" and current.get("env")):
        return "disabled"
    await asyncio.to_thread(bind_entry, name, path, entry, provision)
    if current.get("connection_state") == "connected":
        return "connected"
    if (
        provision
        and current.get("enabled") is True
        and current.get("connection_state") in ("failed", "disconnected")
    ):
        return (
            "connected"
            if (await rpc("mcp.connect", dict(name=name))).get("type") == "connected"
            else "failed"
        )
    return "disabled"


async def ensure_literature(rpc, *, provision=True):
    return await connect_service(rpc, SERVER, provision=provision)


async def ready_server(rpc, name, provision=False):
    return await connect_service(rpc, name, provision=provision) == "connected"


async def fresh_call(arguments):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    cfg = spec()
    params = StdioServerParameters(
        command=cfg["command"], args=cfg["args"], env=cfg["env"]
    )
    with open(os.devnull, "w") as err:
        async with stdio_client(params, errlog=err) as (reader, writer):
            async with ClientSession(reader, writer) as client:
                await client.initialize()
                result = await client.call_tool("search", arguments)
                return dict(
                    isError=result.isError, structuredContent=result.structuredContent
                )


def public_terms(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 250:
        return None
    if re.search(
        r"[\x00-\x1f]|sk-[\w-]{18,}|-----BEGIN |(?:api[_-]?key|token|password)\s*[:=]"
        r"|(?:/Users/|/home/|[A-Za-z]:\\)", value, re.I,
    ):
        return None
    return value.strip()


async def search(query, source="all", limit=5):
    from .literature.identifiers import arxiv_id, exact_doi

    query = public_terms(query)
    if not query:
        raise LiteratureUnavailable("请只提供公开检索词或论文编号。")
    if source == "arxivid":
        query = arxiv_id(query)
        if not query:
            raise LiteratureUnavailable("请提供完整的 arXiv 编号，例如 1706.03762。")
    if source == "doi" and not exact_doi(query):
        raise LiteratureUnavailable("请提供完整的 DOI，例如 10.1038/nature14539。")
    if source in ("doi", "crossref") and exact_doi(query):
        query = exact_doi(query)
    async with local_gateway() as rpc:
        try:
            status = await ensure_literature(rpc, provision=False)
            details = (
                (await rpc("mcp.show", dict(name=SERVER)))["item"]
                if status == "connected"
                else {}
            )
        except (ValueError, KeyError, RuntimeError) as exc:
            raise LiteratureUnavailable(
                "sdliterature 注册失败或同名配置冲突，请检查宿主 MCP 管理。"
            ) from exc
        if (
            status != "connected"
            or not matches(details)
            or details.get("transport") != "stdio"
            or details.get("enabled") is False
            or details.get("connection_state") != "connected"
        ):
            raise LiteratureUnavailable(
                "sdliterature 未连接。请在 WorkSwarm 的 MCP 管理中启用并连接，若缺失请在科研笔记设置中重试导入。"
            )
        # An older connected worker treats Crossref DOI queries as fuzzy text.
        route = "doi" if source == "crossref" and exact_doi(query) else source
        arguments = dict(query=query, limit=limit, source=route)
        listed = (await rpc("mcp_app.list_tools", dict(server=SERVER))).get("tools", [])
        if "search_all" in {x.get("name") for x in listed}:
            reply = await rpc(
                "mcp_app.call_tool",
                dict(server=SERVER, tool="search", arguments=arguments),
            )
        elif {x.get("name") for x in listed} == {"search"} and "search_all" in {
            x.get("name") for x in details.get("tools", [])
        }:
            # beta1 can retain a previous stdio process until restart, even
            # after it successfully probes and applies the managed update.
            reply = await fresh_call(arguments)
        else:
            raise RuntimeError("Unexpected MCP tool list")
        return paper_records(reply, query, source, limit)


# Only the read-only, pinned bibliographic contracts can use this path.
PAPER_SOURCES = {
    "arxiv_get_paper": "arxivid", "arxiv_search": "arxiv",
    "pubmed_search": "pubmed", "europe_pmc_search": "europepmc",
}


def paper_providers(status):
    providers = {}
    for key, entry in status.get("hostSources", {}).get("used", {}).items():
        if key in PAPER_SOURCES:
            name = f"mcp_{entry['server']}_{entry['tool']}"
            if re.fullmatch(r"mcp_[A-Za-z0-9._-]{1,120}", name):
                providers[name] = (key, entry)
    return providers


async def host_papers(permission, query, limit):
    """The model cannot choose the server, method or arbitrary arguments."""
    provider = paper_providers(report()).get(permission)
    if not provider:
        raise LiteratureUnavailable("请在科研笔记的 MCP 例外中授权一个已匹配的宿主文献工具。")
    key, entry = provider
    source = PAPER_SOURCES[key]
    if not public_terms(query) or type(limit) is not int or not 1 <= limit <= 10:
        raise ValueError("Invalid public query")
    if source == "arxivid":
        if not re.fullmatch(r"(?:[0-9]{4}[.][0-9]{4,5}|[a-zA-Z.-]+/[0-9]{7})(?:v[1-9][0-9]*)?", query):
            raise LiteratureUnavailable("已授权按 arXiv 编号查询，请只传论文编号。")
        args = {"identifier": query}
    else:
        args = {"query": query, "limit": limit}
    async with local_gateway() as rpc:
        plan = await host_sources(rpc)
        if plan["used"].get(key) != entry:
            raise LiteratureUnavailable("已授权的宿主文献工具离线或已变更，请自检后重新核对。")
        reply = await rpc("mcp_app.call_tool", dict(**entry, arguments=args))
    if reply.get("isError"):
        detail = reply.get("structuredContent") or {}
        code = detail.get("statusCode") if isinstance(detail, dict) else None
        error = f"HTTP {code}" if type(code) is int and 400 <= code <= 599 else "请求失败"
        raise LiteratureUnavailable(f"{permission} · {error}，本次未取得题录。")
    papers = paper_records(reply, query, source, limit)
    papers["provider"] = permission
    return papers


def paper_records(reply, query, source, limit):
    data = reply.get("structuredContent") or {}
    if reply.get("isError") or not isinstance(data.get("records"), list):
        raise ValueError("No verifiable response")
    rows = []
    from .literature.identifiers import arxiv_matches, doi_matches

    # During a hot upgrade WorkSwarm may still serve a previous MCP worker.
    filter_records = arxiv_matches if source == "arxivid" else doi_matches
    for r in filter_records(data["records"], query)[:limit]:
        url = str(r.get("url") or "")
        if not url.startswith(("https://", "http://")):
            continue
        rows.append(
            dict(
                title=str(r["title"])[:240],
                url=url[:400],
                identifier=str(r["identifier"])[:160],
                year=str(r.get("year") or "")[:6],
                source=str(r.get("source") or source)[:30],
                doi=str(r.get("doi") or "")[:180],
                # Keep the server's eight-name metadata window for CSL and
                # provenance. Truncate the preview only at display time.
                authors=[str(n)[:200] for n in (r.get("authors") or [])[:8]],
                scope="abstract" if r.get("abstract") else "metadata",
                abstract=str(r.get("abstract") or "")[:520],
            )
        )
    return dict(
        query=query,
        source=source,
        rows=rows,
        failed=(data.get("data") or {}).get("failed", []),
        counts=(data.get("data") or {}).get("counts", {}),
        at=data.get("retrievedAt"),
    )


def report():
    try:
        return json.loads(STAMP.read_text())
    except (OSError, ValueError):
        return {}


def publish(result):
    temp = STAMP.with_name(uuid.uuid4().hex + ".tmp")
    temp.write_text(
        json.dumps(dict(result, checked=int(time.time()))), encoding="utf-8"
    )
    temp.replace(STAMP)


async def provision():
    STATE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    publish(dict(stage="正在解压并验证内置 Python 和实验依赖…" if runtime_env.BUNDLE
                 else "检查运行环境，缺少依赖时自动安装…"))
    try:
        runtime = await asyncio.to_thread(runtime_env.prepare, STATE_DIR)
    except Exception as exc:
        reason = runtime_env.explain(exc)
        result = dict(failed=["runtime"], stage=reason)
        publish(result)
        return result
    publish(dict(runtime=runtime, stage="正在连接并检查三个 MCP 服务…"))
    try:
        result = await import_resources()
    except Exception:
        result = dict(
            failed=["gateway"], stage="无法访问 WorkSwarm 网关，请确认宿主已启动"
        )
    result["runtime"] = runtime
    publish(result)
    return result


async def bootstrap():
    for delay in (0, 3, 10):
        await asyncio.sleep(delay)
        try:
            result = await provision()
            if not result["failed"] or "runtime" in result["failed"]:
                return
        except Exception as e:
            logging.getLogger(__name__).warning(
                "SD resources incomplete (%s)", type(e).__name__
            )


_started = False


def activate(force=False):
    global _started
    if _tasks:
        return
    if not force and _started:
        last = report()
        if not last.get("failed") or time.time() - last.get("checked", 0) < 60:
            return
    task = asyncio.create_task(bootstrap())
    _started = True
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
