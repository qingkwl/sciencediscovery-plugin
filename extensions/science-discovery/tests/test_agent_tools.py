import sys, json, unittest, tempfile
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from package.plugins.research import (
    agent_tools as tools,
    extension,
    output_files,
    assist,
)
from openjiuwen.core.common.utils.schema_utils import SchemaUtils


class ToolCases(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.host = extension.Research()
        self.snap = NS(exists=False, version=0)

        async def save(ref, value, expected_version):
            self.assertEqual(self.snap.version, expected_version)
            self.snap.value = value
            self.snap.exists = True
            self.snap.version += 1

        self.ops = NS(
            session_context=NS(session_id="test", metadata={}),
            state=NS(set=save, get=AsyncMock(return_value=self.snap)),
            tool=NS(register=AsyncMock()),
        )
        self.turn = dict(user_query="创建一个本地实验", request_id="req")
        self.host.inflight[self.host.sid(self.ops)] = self.turn

    async def call(self, name, **kw):
        return await tools.invoke(self.host, self.ops, name, kw)

    def test_brief_intent_is_narrow(self):
        f = extension.composer.brief_turn
        for q in ("谢谢！", "Hello", "您好"):
            self.assertEqual(f(q, [], {"mode": "off"}), "social")
        for q in ("你好，查一下论文", "PUCT 怎么用", "如何禁止调用工具？",
                  "请不要调用工具吗？", "不要调用工具 A", "解释「不要调用工具」",
                  "谢谢，查询 Evolve 进度", "hello, calculate this", "Do not use tools?"):
            self.assertIsNone(f(q, [], {"mode": "off"}))
        for q in ("不要调用任何工具，回答问题", "只解释，不要用工具。",
                  "Please do not call tools.", "用 PUCT 优化函数，不要调用工具"):
            self.assertEqual(f(q, [], {"mode": "off"}), "no_tools")
            self.assertIsNone(f(q, ["evolve-design"], {"mode": "off"}))
            self.assertEqual(f(q, [], {"mode": "tree"}), "no_tools")

    async def test_no_tools_does_not_advance_an_open_experiment_or_tree(self):
        for mode in ("tree", "evolve"):
            state = extension.unpack(NS(exists=False))
            state.update(mode=mode)
            if mode == "evolve":
                extension.experiment.create(state, "优化压缩算法")
            await self.ops.state.set(None, state, expected_version=self.snap.version)
            initial = json.dumps(state, sort_keys=True)
            for q in ("你好", "不要调用工具，解释一下数值稳定性。"):
                msg = {"type": "user input", "origin_kind": "external_user_authored",
                       "source": "webui", "content": q}
                event = NS(event_input=NS(turn_id=q, text="你收到一条消息：\n"+json.dumps(msg)))
                await self.host.start(event, self.ops, AsyncMock())
                owner = self.host.inflight[self.host.sid(self.ops)]
                self.assertIn("brief", owner)
                self.assertEqual(owner["mode"], mode)
                await self.host.complete(event, self.ops, AsyncMock())
                self.assertEqual(json.dumps(self.snap.value, sort_keys=True), initial)
        self.ops.tool.register.assert_not_awaited()

    async def test_explicit_no_tools_is_one_turn_only(self):
        async def start(q):
            msg = {"type": "user input", "origin_kind": "external_user_authored",
                   "source": "webui", "content": q}
            event = NS(event_input=NS(turn_id=q, text="你收到一条消息：\n"+json.dumps(msg)))
            await self.host.start(event, self.ops, AsyncMock())
            return self.host.inflight[self.host.sid(self.ops)]
        first = await start("用 PUCT 优化函数，不要调用工具。")
        self.assertEqual(first["brief"], "no_tools")
        self.ops.tool.register.assert_not_awaited()
        self.assertFalse(self.snap.exists)
        child = AsyncMock()
        call = NS(tool_call_id="call", tool_name="get_evolve_budget")
        await self.host.check(NS(event_input=call), self.ops, child)
        out = await self.host.call(NS(event_input=[call]), self.ops, child)
        child.assert_not_awaited()
        self.assertIn("不调用工具", out[0].text)
        second = await start("调用 get_evolve_budget 查看实验限制")
        self.assertNotIn("brief", second)
        self.assertEqual(self.ops.tool.register.await_count, len(tools.NAMES))

    async def test_public_literature(self):
        record = dict(
            rows=[
                dict(
                    url="https://doi.org/10.1038/nature14539",
                    identifier="10.1038/nature14539",
                )
            ],
            failed=["europepmc"],
            query="urban heat island",
            source="all",
        )
        with patch.object(
            tools.setup_sd, "search", AsyncMock(return_value=record)
        ) as search:
            result = await self.call("search_literature", query="urban heat island")
            search.assert_awaited_once_with("urban heat island", "all", 5)
            self.assertTrue(result["saved"])
            self.assertEqual(self.snap.value["branches"][0]["papers"], record)
            self.assertEqual(result["failed"], ["europepmc"])
            self.assertNotIn("paid_search", extension.ALLOWED)

    async def test_literature_can_follow_up_beyond_five_searches(self):
        async def find(query, source, limit):
            return dict(query=query, source=source, rows=[dict(identifier=query)])

        queries = [f"migration navigation study {i}" for i in range(7)]
        with patch.object(tools.setup_sd, "search", AsyncMock(side_effect=find)) as search:
            for query in queries:
                result = await self.call("search_literature", query=query)
                self.assertNotIn("error", result)
                self.assertTrue(result["saved"])
            self.assertEqual(search.await_count, len(queries))
            denied = await self.call("search_literature", query="password=1234")
            self.assertIn("error", denied)
            self.assertEqual(search.await_count, len(queries))
        snapshot = extension.lab.literature_snapshot(self.turn["lookups"])
        self.assertEqual([s["query"] for s in snapshot["searches"]], queries)
        self.assertEqual([row["identifier"] for row in snapshot["rows"]], queries)
        self.assertEqual(self.snap.value["branches"][0]["papers"]["query"], queries[-1])

    async def test_invalid_queries(self):
        with patch.object(tools.setup_sd, "search", AsyncMock()) as search:
            for args in (
                {"query": " "},
                {"query": "password=1234"},
                {"query": "heat", "source": "weird"},
                {"query": "heat", "limit": 11},
            ):
                self.assertIn("error", await self.call("search_literature", **args))
            search.assert_not_awaited()

    async def test_disabled_literature(self):
        from contextlib import asynccontextmanager

        sd = tools.setup_sd
        calls = []

        async def rpc(method, args):
            calls.append(method)
            if method == "mcp.list":
                return dict(
                    items=[
                        dict(
                            name=sd.SERVER, connection_state="connected", enabled=False
                        )
                    ]
                )
            if method == "mcp.show":
                return dict(
                    item=dict(sd.spec(), enabled=False, connection_state="connected")
                )
            raise AssertionError(method)

        @asynccontextmanager
        async def gateway():
            yield rpc

        with patch.object(sd, "local_gateway", gateway):
            out = await self.call("search_literature", query="urban heat island")
            self.assertIn("未连接", out["error"])
            self.assertEqual(calls, ["mcp.list", "mcp.show"])

    async def test_shell_honours_host_permission_and_reuses_command(self):
        self.ops.tool.check = AsyncMock()
        self.ops.tool.call = AsyncMock(return_value=NS(text="real output", result=NS(success=True)))
        for decision in ("deny", "ask"):
            self.ops.tool.check.return_value = NS(decision=decision)
            reply = await self.call("run_shell", command="pwd")
            self.assertIn("error", reply)
            self.ops.tool.call.assert_not_awaited()
        self.ops.tool.check.return_value = NS(decision="allow")
        reply = await self.call("run_shell", command="pwd")
        self.assertTrue(reply["success"])
        self.assertEqual(reply["output"], "real output")
        self.ops.tool.check.assert_awaited_with("bash", {"command": "pwd"})
        self.ops.tool.call.assert_awaited_once_with("bash", {"command": "pwd"})

    async def test_shell_does_not_guess_unsupported_options_or_stale_approval(self):
        self.ops.tool.check = AsyncMock()
        self.ops.tool.call = AsyncMock()
        for args in ({"command": ""}, {"command": "cmd", "cwd": ".."},
                     {"scriptPath": "task.sh"}, {"command": "cmd", "background": True}):
            self.assertIn("error", await self.call("run_shell", **args))
        self.ops.tool.check.assert_not_awaited()

        async def leave(*args):
            self.host.inflight.clear()
            return NS(decision="allow")
        self.ops.tool.check.side_effect = leave
        self.assertIn("error", await self.call("run_shell", command="pwd"))
        self.ops.tool.call.assert_not_awaited()

    def declaration(self, text="Report body"):
        self.ops.tool.check = AsyncMock(return_value=NS(decision="allow"))
        self.ops.session = NS(read_file=AsyncMock(return_value={
            "status": "ready", "file": {"content": text, "size": len(text.encode()), "mimeType": "text/markdown"}
        }))
        self.turn.update(user_query="生成统计报告", trace=[dict(name="run_shell", id="c1", sha="a")])
        return dict(path="outputs/analysis.md", name="analysis.md")

    async def test_file_claims_attach_only_to_verified_report(self):
        from package.plugins.research import memory, report_refs, source_claims

        args = self.declaration("Salinity rose [sourcefile2].")
        self.ops.tool.call = AsyncMock(return_value=NS(result=NS(success=True, data=dict(
            file_path="/assets/a.csv", start_line=1, end_line=2, line_count=2,
            content="     1\tindex,value\n     2\t1,2"))))
        refs = dict(content="Salinity rose", cites_source_file_aliases={"sourcefile2": "id1"})
        with patch.object(source_claims, "uploads", AsyncMock(return_value={"id1": "/assets/a.csv"})):
            self.assertIn("error", await self.call("declare_claim", **refs))
            result = await self.call("query_graph", query="a.csv")
            self.assertEqual(result["hits"][0]["extra"]["file_id"], "id1")
            self.ops.tool.check.return_value = NS(decision="ask")
            self.assertEqual((await self.call("declare_claim", **refs))["error"], "host_permission_required")
            self.ops.tool.call.assert_not_awaited()
            self.ops.tool.check.return_value = NS(decision="allow")
            self.assertEqual((await self.call("declare_claim", **refs))["status"], "pending_artifact")
            self.assertFalse(self.snap.exists)
            self.declaration("wrong [sourcefile1]")
            self.assertIn("error", await tools.invoke(self.host, self.ops, "declare_artifact", args))
            self.assertFalse(self.snap.exists)
            self.declaration("Salinity rose [sourcefile2].")
            receipt = await tools.invoke(self.host, self.ops, "declare_artifact", args)
            self.assertEqual(receipt["version_id"], "version-2")
            self.assertNotIn("file_claims", self.turn)
            state = self.snap.value
            source, report = state["versions"]
            self.assertEqual(source["upload_id"], "id1")
            ref, = report_refs.packet(state, report)["references"]
            self.assertEqual((ref["label"], ref["filename"]), ("sourcefile2", "uploads/a.csv"))
            self.assertEqual(ref["text"], "index,value\n1,2")
            self.assertIn(["v2", "v1", "引用文件"], memory.project(state)["edges"])
            source["text"] += "changed"
            self.assertIn("error", report_refs.reader(state, report)["references"][0])

    async def test_graph_reads_declared_origin(self):
        from package.plugins.research import memory
        args = self.declaration()
        await tools.invoke(self.host, self.ops, "declare_artifact", args)
        self.assertTrue(any(n["kind"] == "成果" for n in memory.project(self.snap.value)["nodes"]))

    async def test_declare_artifact_and_revise(self):
        import hashlib
        args = self.declaration()
        async def publish():
            return await tools.invoke(self.host, self.ops, "declare_artifact", args)

        receipt = await publish()
        self.assertEqual(receipt["sha256"], hashlib.sha256(b"Report body").hexdigest())
        self.assertFalse(receipt["unchanged"])
        self.ops.tool.check.assert_awaited_once_with("read_file", {"file_path": args["path"]})
        self.ops.session.read_file.assert_awaited_once_with(path=args["path"])
        self.assertEqual(self.snap.value["versions"][0]["request_id"], "req")
        self.assertEqual(self.snap.value["versions"][0]["tools"][0]["id"], "c1")
        self.assertTrue((await publish())["unchanged"])
        self.assertEqual(self.snap.version, 1)
        self.turn["request_id"] = "r2"
        self.declaration("Edited report")
        self.assertIn("error", await publish())
        args.update(artifact_id=receipt["artifact_id"], base_version_id="stale")
        self.assertIn("error", await publish())
        args.update(base_version_id=receipt["version_id"])
        revised = await publish()
        self.assertNotEqual(receipt["version_id"], revised["version_id"])
        self.assertEqual(receipt["artifact_id"], revised["artifact_id"])
        self.assertEqual([v["text"] for v in self.snap.value["versions"]], ["Report body", "Edited report"])
        self.assertNotIn("sent", self.turn)

    async def test_declaration_keeps_identity_when_history_is_trimmed(self):
        from package.plugins.research import evidence, lab

        with patch.object(lab, "VERSION_LIMIT", 1):
            args = self.declaration()
            first = await tools.invoke(self.host, self.ops, "declare_artifact", args)
            self.turn["request_id"] = "second"
            self.declaration("revised")
            args.update(artifact_id=first["artifact_id"], base_version_id=first["version_id"])
            latest = await tools.invoke(self.host, self.ops, "declare_artifact", args)
            self.assertEqual(first["artifact_id"], latest["artifact_id"])
            versions = self.snap.value["versions"]
            self.assertEqual(len(versions), 1)
            rows = [dict(checksum=latest["sha256"], path="research/v.md", objectPath="obj", size=7)]
            item, = evidence._artifacts(versions, rows, "sid", "project", "title")
            self.assertEqual(item["origin"], "llm_declared")
            self.assertEqual(item["id"], first["artifact_id"])
            self.assertEqual(item["versions"][0]["id"], latest["version_id"])
            replay = await tools.invoke(self.host, self.ops, "declare_artifact", self.declaration("revised"))
            self.assertEqual(replay["artifact_id"], first["artifact_id"])

    async def test_resume_card_follows_only_own_committed_receipt(self):
        self.turn.update(turn="turn", trace=[{"name": "read_file", "id": "call"}])
        event = NS(event_input=NS(door="tool-result"))

        async def observe(session="test", status="persisted", request="new", call="call"):
            row = dict(event_type="chat.tool_result", request_id=request,
                       tool_name="read_file", tool_call_id=call)
            receipt = NS(status=status, session_id=session, history_record=row)
            handler = AsyncMock(return_value=receipt)
            self.assertIs(await self.host.result_request(event, self.ops, handler), receipt)
            handler.assert_awaited_once_with(event)

        await observe("another")
        await observe(status="duplicate")
        await observe(call="other")
        self.assertEqual(extension.delivery_request(self.turn), "req")
        await observe()
        self.assertEqual(extension.delivery_request(self.turn), "new")
        await observe(request="ambiguous")
        self.assertEqual(extension.delivery_request(self.turn), "req")

    async def test_resume_snapshot_stays_with_final_message(self):
        await tools.invoke(self.host, self.ops, "declare_artifact", self.declaration())
        self.turn.update(turn="turn", passive=True, ix=0, mode="off", result_requests={("run_shell", "c1"): "resumed"})
        event = NS(event_input=NS(turn_id="turn", reason="completed", answer="done"))
        with patch.object(output_files, "remember", AsyncMock(return_value=[])), \
                patch.object(self.host, "repaint", AsyncMock()) as repaint:
            await self.host.complete(event, self.ops, AsyncMock())
        repaint.assert_awaited_once_with(self.ops, dict(request="resumed"))
        self.assertEqual(extension.declared_versions(self.snap.value, "req"), [])
        v, = extension.declared_versions(self.snap.value, "resumed")
        self.assertEqual(v["request_id"], "req")
        self.assertIn("snapshot_1", str(extension.reply_view(self.snap.value, "resumed")))

    async def test_declared_reader_is_tied_to_verified_message(self):
        await tools.invoke(self.host, self.ops, "declare_artifact", self.declaration())
        state = self.snap.value
        self.assertEqual(extension.declared_versions(state, "other"), [])
        self.assertEqual(len(extension.declared_versions(state, "req")), 1)
        shown = str(extension.reply_view(state, "req", {"id": "outputs/analysis.md"}))
        self.assertEqual(shown.count("snapshot_1"), 1)
        self.assertNotIn("out_id", shown)
        self.assertNotIn("snapshot_1", str(extension.reply_view(state, "other")))
        state["versions"][0]["text"] = "stale"
        self.assertEqual(extension.declared_versions(state, "req"), [])

    async def test_declaration_rejects_nonworkspace_inputs(self):
        self.declaration()
        for path in ("", ".", "/abs.md", "../draft.md", "docs/../out.md", "d//a.md",
                     ".env.md", "b.exe", "x.md\x00", "C:/tmp/file.md"):
            self.assertIn("error", await self.call("declare_artifact", path=path))
        self.ops.tool.check.assert_not_awaited()
        self.ops.session.read_file.assert_not_awaited()
        self.assertFalse(self.snap.exists)

    async def test_declaration_rechecks_permission_and_live_turn(self):
        self.declaration()
        for permission in ("ask", "deny"):
            self.ops.tool.check.return_value = NS(decision=permission)
            self.assertIn("error", await self.call("declare_artifact", path="x.md"))
        self.ops.session.read_file.assert_not_awaited()
        async def switch(**kw):
            self.host.inflight.clear()
            return {"status": "ready", "file": {"content": "old"}}
        self.ops.tool.check.return_value = NS(decision="allow")
        self.ops.session.read_file.side_effect = switch
        self.assertEqual((await self.call("declare_artifact", path="x.md"))["error"], "inactive_tool_context")
        self.assertFalse(self.snap.exists)

    async def test_declaration_rejects_empty_or_oversize_content(self):
        for text in (" ", "a" * 50001):
            self.declaration(text)
            self.assertIn("error", await self.call("declare_artifact", path="x.md"))
        self.assertFalse(self.snap.exists)

    async def test_native_cards(self):
        await tools.register(self.ops)
        cards = [v.args[0].card for v in self.ops.tool.register.await_args_list]
        self.assertEqual(len(cards), len(tools.NAMES))
        self.assertIn("declare_artifact", {c.name for c in cards})
        self.assertIn("get_report_sources", {c.name for c in cards})
        self.assertIn("execution_status", {c.name for c in cards})
        self.assertIn("execution_logs", {c.name for c in cards})
        self.assertIn("execution_cancel", {c.name for c in cards})
        self.assertEqual({c.name for c in cards}, tools.NAMES)
        for c in cards:
            self.assertIn(c.name, extension.ALLOWED)
        card = next(c for c in cards if c.name == "create_evolve_run")
        parsed = SchemaUtils.format_with_schema(
            dict(statement="优化无损压缩算法", local=True),
            card.input_params,
            skip_none_value=False,
        )
        self.assertEqual((await self.call(card.name, **parsed))["status"], "design")

    async def test_inactive(self):
        self.assertIn(
            "error", json.loads(await tools.implementation("get_evolve_budget")())
        )

    async def test_history_lookup_enriches_only_matching_program_snapshot(self):
        import copy
        record = dict(kind="program", jobId="j", runId="r", version=4, scorecard="sc",
                      status="done", result="复评分最高为 #1。已评测 2 个新候选")
        job = dict(id="j", version=4, scorecard="sc", winner=1, metric="err",
                   direction="minimize", nodes=[
                       dict(index=0, score=0.0, text="x=0"),
                       dict(index=1, score=1.0, text="x=1"),
                       dict(index=2, score=1.0, text='"v2"\nx=1')])
        state = extension.unpack(self.snap)
        state.update(sd_history={"r": record}, experiments=[job])
        self.snap.exists = True
        self.snap.value = state
        old = copy.deepcopy(state)
        by_run = await self.call("get_evolve_run", runId="r")
        self.assertEqual(by_run, await self.call("get_evolve_run", runId="j"))
        self.assertEqual(by_run["tiedTopIndices"], [1,2])
        self.assertIn("正文重复", by_run["result"])
        self.assertEqual(self.snap.value, old)
        for field in ("id", "scorecard", "version"):
            state["experiments"] = [{**job, field: "unrelated"}]
            self.assertEqual(await self.call("get_evolve_run", runId="r"), record)
        state["sd_history"] = {}
        self.assertEqual(await self.call("get_evolve_run", runId="r"), {"status":"not_found"})

    async def test_model_status_answers_keep_original_tree_anchor(self):
        self.turn.update(turn="lookup", mode="tree", chat_input=True, ix=0,
                         trace=[dict(name="get_evolve_run"), dict(name="get_idea_research")])
        event = NS(event_input=NS(turn_id="lookup", reason="completed", answer="已完成。"))
        reply = await self.host.complete(event,self.ops,AsyncMock(return_value="host"))
        self.assertEqual(reply,"host")
        self.assertEqual(self.snap.version,0)
        self.assertNotIn(self.host.sid(self.ops), self.host.inflight)

    async def test_live_tree_prompt_is_not_a_request_for_a_new_card(self):
        from package.plugins.research import conversation
        s = extension.unpack(self.snap)
        s["mode"] = "tree"
        s["branches"][0].update(research=dict(nodes=[{},{}]), name="积分")
        node,kind=conversation.prepare(s,"节点 2",[])
        self.assertEqual(kind,"local")
        self.assertNotIsInstance(node,conversation.SnapshotAnswer)
        for q,trace in (("请用 get_evolve_run 查询旧实验", [dict(name="get_evolve_run")]),
                        ("解释一下刚才的误差", [])):
            control,kind=conversation.prepare(s,q,[])
            self.assertIsInstance(control,conversation.SnapshotAnswer)
            self.assertIsNone(kind)
            self.turn.update(turn="follow-up", mode="tree", chat_input=True, ix=0,
                             control=control, job_kind=kind, trace=trace)
            self.host.inflight[self.host.sid(self.ops)] = self.turn
            event = NS(event_input=NS(turn_id="follow-up", reason="completed", answer="答复"))
            await self.host.complete(event,self.ops,AsyncMock())
            self.assertEqual(self.snap.version,0)
            self.assertNotIn(self.host.sid(self.ops),self.host.inflight)

    async def test_plain_chat_lookup_lifecycle(self):
        plan = await self.call("create_evolve_run", statement="无损压缩")
        extension.update(self.snap.value, "pick_off", None)
        before = json.dumps(self.snap.value)
        stamp = self.snap.version
        event = NS(
            event_input=NS(
                turn_id="after-close",
                text="你收到一条消息：\n"
                + json.dumps(
                    {
                        "type": "user input",
                        "origin_kind": "external_user_authored",
                        "source": "webui",
                        "content": "请查一下刚才的进展和预算",
                    }
                ),
            )
        )
        await self.host.start(event, self.ops, AsyncMock())
        prompt = NS(text="原生会话")
        for handler in (self.host.prompt, self.host.attach):
            self.assertIs(
                await handler(event, self.ops, AsyncMock(return_value=prompt)), prompt
            )
        cards = {
            r.args[0].card.name: r.args[0].source
            for r in self.ops.tool.register.await_args_list
        }
        calls = (
            NS(
                tool_name="get_evolve_run",
                tool_call_id="a",
                arguments={"runId": plan["runId"]},
            ),
            NS(tool_name="get_evolve_budget", tool_call_id="b", arguments="{}"),
        )

        async def execute(batch):
            import asyncio

            run, budget = await asyncio.gather(
                cards["get_evolve_run"](**calls[0].arguments),
                cards["get_evolve_budget"](),
            )
            return (
                extension.ToolCallEventOutput("a", text=run),
                extension.ToolCallEventOutput("b", text=budget),
            )

        run, budget = await self.host.call(NS(event_input=calls), self.ops, execute)
        self.assertEqual(json.loads(run.text), plan)
        self.assertEqual(json.loads(budget.text)["active"], plan)
        self.assertIsNone(tools.BOUND.get())
        self.assertEqual((await self.call("get_idea_research"))["status"], "not_found")
        for name in tools.NAMES - tools.LOOKUPS:
            self.assertIn("只能查询", (await self.call(name))["error"])
        await self.host.complete(event, self.ops, AsyncMock())
        self.assertNotIn(self.host.sid(self.ops), self.host.inflight)
        self.assertIn("error", await self.call("get_evolve_budget"))
        self.assertEqual(json.dumps(self.snap.value), before)
        self.assertEqual(self.snap.version, stamp)

    async def test_wrapped_lookup_still_uses_host_gate(self):
        await self.call("create_evolve_run", statement="无损压缩")
        self.turn["trace"] = []
        target = "get_evolve_budget"
        call = NS(
            tool_name="tool_call",
            tool_call_id="wrapped",
            arguments=json.dumps(dict(name=target, args={})),
        )
        event = NS(event_input=(call,))

        async def execute(event):
            text = await tools.implementation(target)()
            self.assertIn(
                "error", json.loads(await tools.implementation("get_evolve_run")())
            )
            return (extension.ToolCallEventOutput("wrapped", text=text),)

        response = await self.host.call(event, self.ops, execute)
        self.assertEqual(json.loads(response[0].text)["active"]["status"], "design")
        deny = (extension.ToolCallEventOutput("wrapped", text="host denied"),)
        self.assertEqual(
            await self.host.call(event, self.ops, AsyncMock(return_value=deny)), deny
        )
        call.arguments = dict(name=target, args={}, unexpected=True)
        blocked = AsyncMock()
        self.assertEqual(
            (await self.host.call(event, self.ops, blocked))[0].text, extension.DENIED
        )
        blocked.assert_not_awaited()

    async def test_history_after_chat_replaces_design(self):
        plan = await self.call("create_evolve_run", statement="无损压缩")
        d = self.snap.value["design"]
        d.update(
            status="done",
            job=dict(id="worker-id", nodes=[{}, {}], holdout=dict(raw=100, size=75)),
        )
        prior = await self.call("get_evolve_run", runId="worker-id")
        self.assertEqual(prior["holdout"]["ratio"], 0.75)
        extension.experiment.create(self.snap.value, "改进文本")
        for rid in (plan["runId"], "worker-id"):
            self.assertEqual(await self.call("get_evolve_run", runId=rid), prior)
        self.assertEqual(
            (await self.call("get_evolve_run", runId="foreign"))["status"], "not_found"
        )

    async def test_scope_and_stop(self):
        a = await self.call("create_evolve_run", statement="无损压缩", local=True)
        self.assertTrue(a["requiresConfirmation"])
        self.assertIn("error", await self.call("stop_evolve_run", runId=a["runId"]))
        self.turn["user_query"] = "停止实验"
        self.assertEqual(
            (await self.call("stop_evolve_run", runId="someone-else"))["status"],
            "not_found",
        )
        self.assertEqual(
            (await self.call("stop_evolve_run", runId=a["runId"]))["status"],
            "cancelled",
        )
        self.assertEqual((await self.call("get_evolve_run"))["status"], "cancelled")

    async def test_explicit_user_budget(self):
        plan = await self.call(
            "create_evolve_run", statement="优化无损字节压缩算法 6 次扩展", expansions=5
        )
        self.assertEqual(plan["expansions"], 6)
        self.assertTrue(plan["requiresConfirmation"])

    async def test_budget(self):
        result = await self.call(
            "create_evolve_run", statement="改进文本", expansions=4
        )
        self.assertIn("error", result)
        self.assertFalse(self.snap.exists)

    async def test_direct(self):
        self.turn["user_query"] = "直接运行本地压缩，使用 data.txt"
        self.ops.session = NS(
            read_file=AsyncMock(
                return_value={"file": {"content": Path(__file__).read_text()}}
            )
        )
        a = await self.call(
            "create_evolve_run",
            statement="无损压缩",
            local=True,
            expansions=2,
            samplePath="data.txt",
        )
        self.assertEqual(a["status"], "queued")
        self.assertEqual(self.snap.value["design"]["queuedRequest"], "req")
        self.assertIn("已提交", a["note"])
        self.assertEqual((await self.call("get_evolve_run"))["runId"], a["runId"])
        self.assertIn(
            "error",
            await self.call("create_evolve_run", statement="无损压缩", local=True),
        )

    async def test_checkpoint_returns_local_step_without_tools(self):
        downstream = AsyncMock()
        self.turn.update(turn="load", local_reply="已接续研究")
        step = NS(event_input=NS(turn_id="load", index=2))
        result = await self.host.step(step, self.ops, downstream)
        self.assertEqual((result.turn_id, result.index), ("load", 2))
        self.assertEqual((result.answer, result.tool_uses), ("已接续研究", ()))
        self.assertEqual(result.stop_reason, "stop")
        tool = NS(tool_name="bash", tool_call_id="1")
        check = await self.host.check(NS(event_input=tool), self.ops, downstream)
        self.assertEqual(check.decision, "deny")
        batch = await self.host.call(NS(event_input=[tool]), self.ops, downstream)
        self.assertIn("不执行工具", batch[0].text)
        downstream.assert_not_awaited()

    async def test_acknowledgement_keeps_engine_idle_and_does_not_create_a_tool_context(self):
        from package.plugins.research import agent_tools
        state = extension.unpack(self.snap)
        state.update(mode="evolve", design={"id":"keep","step":3,"kind":"program",
                     "status":"design","request":"old","algorithm":"puct"})
        await self.ops.state.set(None, state, expected_version=0)
        sid = self.host.sid(self.ops)
        msg = {"type":"user input","origin_kind":"external_user_authored",
               "source":"webui","content":"继续"}
        event = NS(event_input=NS(turn_id="ack",index=1,text="你收到一条消息：\n"+json.dumps(msg)))
        await self.host.start(event, self.ops, AsyncMock())
        self.assertTrue(self.host.inflight[sid]["conversation_only"])
        response=await agent_tools.invoke(self.host,self.ops,"create_evolve_run",{})
        self.assertIn("不授权",response["error"])
        self.assertEqual(extension.unpack(self.snap)["design"],state["design"])

    async def test_exit_context_only_for_explicitly_closed_session(self):
        from jiuwenswarm.extensions_v2.event_types.prompt_context import PromptContextBlock, PromptContextResult
        original = PromptContextResult([PromptContextBlock("currentDate", "today")])
        handler = AsyncMock(return_value=original)
        self.assertIs(await self.host.request_id(NS(), self.ops, handler), original)
        state = extension.unpack(self.snap)
        state.update(mode="off", plain_chat=True)
        await self.ops.state.set(None, state, expected_version=0)
        answer = await self.host.request_id(NS(), self.ops, handler)
        self.assertEqual(len(original.blocks), 1)
        self.assertEqual(answer.blocks[0], original.blocks[0])
        self.assertIn("普通聊天", answer.blocks[-1].text)

    async def test_direct_paper_receipt_does_not_require_or_credit_a_model(self):
        self.ops.session = NS(model=AsyncMock(return_value="unavailable-model"))
        async def submit(turn, result):
            msg = dict(type="user input", origin_kind="external_user_authored", source="webui",
                       content="查文献 doi：10.1038/nature14539")
            req = NS(event_input=NS(turn_id=turn, index=1, text="你收到一条消息：\n"+json.dumps(msg)))
            record = dict(query="10.1038/nature14539", source="doi", rows=result)
            with patch.object(extension.setup_sd, "search", AsyncMock(return_value=record)) as call:
                await self.host.start(req, self.ops, AsyncMock())
                call.assert_awaited_once_with("10.1038/nature14539","doi")
            step = await self.host.step(req, self.ops, AsyncMock(side_effect=AssertionError()))
            done = NS(event_input=NS(turn_id=turn, reason="completed", answer=step.answer))
            await self.host.complete(done, self.ops, AsyncMock())
            return step.answer

        row=dict(title="Deep learning", source="crossref", year="2015",
                 identifier="10.1038/nature14539", url="https://doi.org/10.1038/nature14539")
        self.assertIn(row["title"],await submit("one",[row]))
        published = self.snap.value["versions"][0]
        self.assertIsNone(published["model"])
        self.assertEqual(published["literature"]["rows"], [row])
        self.assertIn("未取得",await submit("two",[]))
        self.assertEqual(len(self.snap.value["versions"]),1)

    async def test_evolve_note_ack_does_not_publish_a_candidate(self):
        state = extension.unpack(self.snap)
        state.update(mode="evolve", reader="@memory")
        self.snap.value, self.snap.exists = state, True
        msg = {"type":"user input", "origin_kind":"external_user_authored",
               "source":"webui", "content":"添加证据：复评集共 80 行"}
        event = NS(event_input=NS(turn_id="note",index=1,text="你收到一条消息：\n"+json.dumps(msg)))
        await self.host.start(event, self.ops, AsyncMock())
        step = await self.host.step(event, self.ops, AsyncMock(side_effect=AssertionError()))
        self.assertIn("已添加", step.answer)
        finished = NS(event_input=NS(turn_id="note", reason="completed", answer=step.answer))
        await self.host.complete(finished, self.ops, AsyncMock())
        saved = extension.unpack(self.snap)
        self.assertEqual(saved["branches"][0]["notes"], ["复评集共 80 行"])
        self.assertFalse(saved.get("versions"))
        self.assertEqual(saved["reader"], "@memory")

    async def test_local_codec_design_skips_host_model(self):
        async def downstream(event):
            self.fail("unexpected model call")
        msg = {"type":"user input", "origin_kind":"external_user_authored",
               "source":"webui", "content":"Evolve：无损压缩，本地搜索 6 次扩展 样本：work/sample.txt"}
        event = NS(event_input=NS(turn_id="local",index=1,text="你收到一条消息：\n"+json.dumps(msg)))
        await self.host.start(event, self.ops, AsyncMock())
        step = await self.host.step(event, self.ops, downstream)
        self.assertIn("本地搜索",step.answer)
        self.assertEqual(step.tool_uses, ())
        self.assertEqual(extension.unpack(self.snap)["design"]["step"],1)

    async def test_continue_after_exit_skips_research_queries(self):
        from dataclasses import make_dataclass
        self.turn.update(mode="off", lookup_only=True, conversation_only=True, attached=False)
        text = make_dataclass("Attachment", [("text", str)])("继续")
        downstream = AsyncMock(return_value=text)
        enriched = await self.host.attach(NS(), self.ops, downstream)
        self.assertIn("最近的对话", enriched.text)
        self.assertEqual(await self.host.attach(NS(), self.ops, downstream), text)
        for name, args in (("get_evolve_budget", {}), ("tool_call", {"name":"get_evolve_run", "args":{}})):
            call = NS(tool_call_id="1", tool_name=name, arguments=args)
            batch = await self.host.call(NS(event_input=[call]), self.ops, downstream)
            self.assertIn("不查询研究", batch[0].text)
        self.assertEqual(downstream.await_count, 2)

    async def test_normal_turn_does_not_inherit_checkpoint_response(self):
        downstream = AsyncMock(return_value="normal")
        event = NS(event_input=NS(turn_id="normal", index=1))
        self.turn.update(turn="load", local_reply="已保存")
        self.assertEqual(await self.host.step(event, self.ops, downstream), "normal")
        self.turn.clear()
        self.assertEqual(await self.host.step(event, self.ops, downstream), "normal")
        self.assertEqual(downstream.await_count, 2)

    async def test_preview_link_stays_local_and_preserves_experiment(self):
        state = extension.unpack(self.snap)
        state.update(mode="evolve", design={"id": "keep", "request":"prev", "status":"done", "step":4, "algorithm":"puct"})
        await self.ops.state.set(None, state, expected_version=0)
        sid = self.host.sid(self.ops)
        self.ops.ui = NS(render=AsyncMock())
        for i, path in enumerate(("outputs/1UBQ.pdb", "work/data.csv", "../bad.csv", "/tmp/bad.pdb")):
            req = str(i)
            self.host.requests[sid] = (req, extension.time.monotonic())
            msg = {"type": "user input", "origin_kind": "external_user_authored",
                   "source": "webui", "content": "预览文件：" + path}
            event = NS(event_input=NS(turn_id=req, index=1, text="你收到一条消息：\n" + json.dumps(msg)))
            await self.host.start(event, self.ops, AsyncMock())
            downstream = AsyncMock()
            result = await self.host.step(event, self.ops, downstream)
            downstream.assert_not_awaited()
            self.assertEqual(result.tool_uses, ())
            self.assertEqual("用 SD 预览" in result.answer, i < 2)
            now = extension.unpack(self.snap)
            self.assertEqual((now["mode"], now["design"]["id"]), ("evolve", "keep"))
            self.assertEqual(now.get("preview_link", {}).get("path"), path if i < 2 else None)
            self.assertNotIn(req, now.get("outputs", {}))
            if i < 2:
                key = now["preview_link"]["key"]
                self.assertIn("pvdoc_" + key, str(extension.view(extension.BAR, now)))
                target = NS(slot_id=extension.BAR)
                for action in ("pvdel_stale", "pvdoc_" + key, "pvdel_" + key):
                    inp = NS(payload={"action_id": action}, target=target)
                    await self.host.handle(NS(event_input=inp), self.ops, AsyncMock(return_value=NS(accepted=True)))
                self.assertNotIn("preview_link", self.snap.value)
                self.assertEqual(self.snap.value["reader"], {"output": path})

    def arm_tree(self):
        state = extension.unpack(NS(exists=False))
        state.update(mode="tree", width=1, template="水处理材料")
        self.assertFalse(extension.update(state, "it_arm", None))
        extension.update(state, "it_edit", None)
        self.assertIn("确认参数，发送后运行", str(extension.view(extension.BAR, state)))
        self.assertTrue(extension.update(state, "it_arm", None))
        self.assertIn("取消自动运行", str(extension.view(extension.BAR, state)))
        return state

    def test_tree_confirmation_invalidated(self):
        for key, value in [("pick_off", None), ("it_width", "2"), ("it_disarm", None),
                           ("it_edit", None)]:
            state = self.arm_tree()
            extension.update(state, key, value)
            self.assertFalse(extension.confirmed_tree(state))
        state = self.arm_tree()
        state["tree_submission"]["at"] -= 301
        self.assertFalse(extension.confirmed_tree(state))

    async def send_armed(self, text):
        sid = self.host.sid(self.ops)
        self.ops.ui = NS(render=AsyncMock())
        await self.ops.state.set(None, self.arm_tree(), expected_version=self.snap.version)
        self.host.requests[sid] = ("req", extension.time.monotonic())
        msg = dict(type="user input", origin_kind="external_user_authored", source="webui", content=text)
        event = NS(event_input=NS(turn_id="t", index=1, text="你收到一条消息：\n"+json.dumps(msg)))
        await self.host.start(event, self.ops, AsyncMock())
        self.assertNotIn("tree_submission", self.snap.value)
        return self.host.inflight[sid]

    async def test_explicit_parameter_approval_runs_one_identified_study(self):
        topic = "Skip literature retrieval. Explore material costs."
        turn = await self.send_armed("/idea-tree "+topic)
        self.assertEqual(turn["prepared_tree"], (0,topic))
        self.assertEqual(turn["tree_config"]["width"], 1)
        with patch.object(assist, "session_model", AsyncMock(return_value="m")):
            result = await self.call("create_idea_research", objective="material costs", materials="")
        self.assertEqual(result["status"], "queued")
        saved = self.snap.value["branches"][0]["research"]
        self.assertEqual(saved["id"], turn["confirmed_tree_id"])
        self.assertEqual(saved["objective"], topic)
        self.assertEqual(saved["settings"]["maxRounds"], 2)
        finished = NS(event_input=NS(turn_id="t", answer="已提交", reason="completed"))
        with patch.object(self.host, "run_study", AsyncMock()) as run:
            await self.host.complete(finished, self.ops, AsyncMock())
            run.assert_awaited_once()
            self.assertEqual(run.await_args.args[-1], "all")

    async def test_armed_does_not_convert_normal_chat_to_approval(self):
        for text in ("你好", "研究树：比较材料", "/idea-tree 不要运行，只讨论材料"):
            turn = await self.send_armed(text)
            self.assertIsNone(turn.get("tree_config"))
            self.assertNotIn("confirmed_tree_id", turn)

    async def test_skip_lookup_survives_rephrased_tool_input(self):
        state = extension.unpack(self.snap)
        objective = "Skip literature retrieval. Explore a material."
        tools.conversation.prepare(state, "/idea-tree " + objective, [])
        self.assertFalse(extension.offer_lookup(state))
        self.turn.update(prepared_tree=(0, objective), tree_searches=[{"query": "stale"}])
        await self.ops.state.set(None, state, 0)
        with patch.object(tools.setup_sd, "search", AsyncMock()) as search:
            result = await self.call("search_literature", query="material")
            self.assertIn("error", result)
            search.assert_not_awaited()
        with patch.object(assist, "session_model", AsyncMock(return_value="m")):
            await self.call("create_idea_research", objective="Explore a material.")
        research = self.snap.value["branches"][0]["research"]
        self.assertEqual(research["objective"], objective)
        materials = json.loads(research["materials"])
        self.assertFalse(materials.get("lookup") or materials.get("retrieved"))

    async def test_same_turn_lookups_freeze_only_with_prepared_tree(self):
        state = extension.unpack(self.snap)
        tools.conversation.prepare(state, "研究树：topic", [])
        self.turn.update(prepared_tree=(0, "topic"))
        await self.ops.state.set(None, state, 0)
        def record(n):
            return dict(identifier=str(n), title=f"Title {n}", source="arxiv",
                        url=f"https://arxiv.org/abs/{n}", abstract="excerpt")
        for i in [0, 4]:
            result = dict(query=f"query{i}", source="all", failed=["crossref"],
                          rows=[record(n) for n in range(i, i + 7)])
            with patch.object(tools.setup_sd, "search", AsyncMock(return_value=result)):
                await self.call("search_literature", query=f"query{i}")
        with patch.object(assist, "session_model", AsyncMock(return_value="m")):
            await self.call("create_idea_research", objective="topic", materials="summary")
        b = self.snap.value["branches"][0]
        data = json.loads(b["research"]["materials"])
        self.assertEqual(data["evidence"], "summary")
        self.assertEqual(data["retrieved"], [record(n) for n in range(10)])
        self.assertEqual(data["lookup"]["searches"][1]["included"], [5, 6, 7, 8, 9, 10])
        self.assertEqual(data["lookup"]["failed"], ["crossref"])
        self.assertEqual(data["citations"], [])
        self.assertNotIn("research", data)
        self.assertTrue(list(extension.literature_trace(data["lookup"] | {"rows": data["retrieved"]})))

    def test_paper_link_exact_host(self):
        def link(url):
            return str(extension.paper_link(dict(url=url)))
        self.assertIn("打开来源", link("https://doi.org/10.1016/abc"))
        for unsafe in ("http://doi.org/x", "https://doi.org@other.com/x",
                       "https://doi.org.invalid/x", "javascript:void()", "https://doi.org/ a"):
            self.assertNotIn("打开来源", link(unsafe))

    async def test_prepared_tree_keeps_selected_paper(self):
        state = extension.unpack(self.snap)
        paper = dict(identifier="test-2", title="Quadrature", year="2020",
                     source="arxiv", url="https://arxiv.org/abs/1203.2445")
        state["branches"][0]["papers"] = dict(rows=[paper])
        key = extension.paper_key(state, paper, 0)
        self.assertTrue(extension.update(state, key, None))
        tools.conversation.prepare(state, "/idea-tree 比较两种求积规则", [])
        self.turn.update(prepared_tree=(0, "比较两种求积规则"))
        await self.ops.state.set(None, state, 0)
        with patch.object(assist, "session_model", AsyncMock(return_value="m")):
            t = await self.call("create_idea_research", objective="改写后的求积问题")
        self.assertEqual(t["objective"], "比较两种求积规则")
        self.assertEqual(len(self.snap.value["branches"]), 1)
        branch = self.snap.value["branches"][0]
        self.assertEqual(json.loads(branch["research"]["materials"])["citations"], [paper])
        branch.update(showResearch=True, study_error="模型达到输出上限")
        page = str(extension.view(extension.PANEL, self.snap.value))
        self.assertIn("模型达到输出上限", page)
        self.assertIn("本轮未完成", page)
        result = await self.call("get_idea_research")
        self.assertEqual(result["status"], "interrupted")
        self.assertEqual(result["reason"], branch["study_error"])

    async def test_old_paper_button_cannot_save_new_results(self):
        state = extension.unpack(self.snap)
        branch = state["branches"][0]
        key = extension.paper_key(state, dict(identifier="first", title="A"), 0)
        branch["papers"] = dict(rows=[dict(identifier="other", title="B")])
        for stale in (key, "savepaper_0"):
            extension.update(state, stale, None)
            self.assertFalse(branch["notes"])
            self.assertIn("已更新", state["chat_note"])

    async def test_prepared_tree_rejects_branch_switch(self):
        state = extension.unpack(self.snap)
        state["branches"].append(dict(name="other", notes=[]))
        state["active"] = 1
        await self.ops.state.set(None, state, 0)
        self.turn.update(prepared_tree=(0, "已选课题"))
        t = await self.call("create_idea_research", objective="另一个课题")
        self.assertIn("error", t)
        self.assertNotIn("research", self.snap.value["branches"][1])

    async def test_tree(self):
        with patch.object(assist, "session_model", AsyncMock(return_value="m")):
            t = await self.call(
                "create_idea_research", objective="城市气温变化", materials="样例"
            )
        self.assertEqual(t["status"], "awaiting_confirmation")
        self.assertEqual(
            (await self.call("get_idea_research"))["researchId"], t["researchId"]
        )
        self.assertEqual(
            (await self.call("get_idea_research", researchId="invalid"))["status"],
            "not_found",
        )

    async def test_attachment(self):
        with tempfile.TemporaryDirectory() as root:
            work = Path(root) / "work"
            work.mkdir()
            p = work / "water.pdb"
            p.write_text("test")
            ops = NS(
                session=NS(
                    root=AsyncMock(return_value=None),
                    cwd=AsyncMock(return_value=str(work)),
                )
            )
            state = {}
            for raw in (str(p), [str(p)], json.dumps([str(p)])):
                entries = output_files.paths(
                    NS(
                        tool_name="send_file_to_user",
                        arguments=json.dumps(dict(abs_file_path_list=raw)),
                    )
                )
                self.assertEqual(entries, [str(p)])
                await output_files.remember(None, state, "a", entries + ["water.pdb"])
                self.assertEqual(len(state["outputs"]["a"]), 1)
            self.assertEqual((await output_files.read(ops, str(p)))["content"], "test")
            self.assertIsNone(await output_files.read(ops, "../o.pdb"))
            outside = work.parent / "o.pdb"
            outside.write_text("no")
            self.assertIsNone(await output_files.read(ops, str(outside)))
            (work / "symlink.pdb").symlink_to(outside)
            self.assertIsNone(await output_files.read(ops, "symlink.pdb"))

    async def test_same_turn_sample_repair_keeps_id_and_budget(self):
        self.turn["user_query"] = "直接运行本地压缩，使用 work/sample_zh_wiki.txt"
        self.ops.session = NS(
            read_file=AsyncMock(
                side_effect=[
                    dict(status="missing", file=None),
                    dict(status="ready", file=dict(content="甲" * 1000)),
                ]
            )
        )
        first = await self.call(
            "create_evolve_run",
            statement="无损压缩",
            local=True,
            expansions=2,
            samplePath="missing.txt",
        )
        self.assertTrue(first["needsInput"])
        self.assertIn("找不到", first["error"])
        corrected = await self.call(
            "create_evolve_run",
            samplePath="work/sample_zh_wiki.txt",
            algorithm="openevolve",
            expansions=9,
        )
        self.assertEqual(corrected["runId"], first["runId"])
        self.assertEqual(corrected["algorithm"], "puct")
        self.assertEqual(corrected["expansions"], 2)
        self.assertEqual(corrected["status"], "queued")
        self.assertFalse(corrected["needsInput"])
        self.assertIsNone(corrected["error"])
        duplicate = await self.call("create_evolve_run", samplePath="different.txt")
        self.assertIn("error", duplicate)
        self.assertEqual(self.ops.session.read_file.await_count, 2)

    async def test_model_sample_does_not_skip_user_checkpoint(self):
        self.turn["user_query"] = "开始搜索"
        self.ops.session = NS(
            read_file=AsyncMock(
                return_value=dict(status="ready", file=dict(content="甲" * 1000))
            )
        )
        first = await self.call("create_evolve_run", statement="无损压缩")
        corrected = await self.call("create_evolve_run", samplePath="work/data.txt")
        self.assertEqual(corrected["runId"], first["runId"])
        self.assertTrue(corrected["requiresConfirmation"])
        self.assertEqual(corrected["step"], 2)
        self.assertEqual(corrected["evaluated"], 0)

    async def test_detached_batch_reads_only_current_session(self):
        import asyncio
        import contextvars

        plan = await self.call("create_evolve_run", statement="无损压缩")
        extension.update(self.snap.value, "pick_off", None)
        self.host.inflight.clear()
        before = json.dumps(self.snap.value)
        stamp = self.snap.version
        run, budget, tree = "get_evolve_run", "get_evolve_budget", "get_idea_research"
        calls = tuple(
            NS(tool_name=n, tool_call_id=n, arguments=a)
            for n, a in (
                (run, {"runId": plan["runId"]}),
                (budget, {}),
                (tree, {}),
                ("stop_evolve_run", {"runId": plan["runId"]}),
            )
        )
        saved = []

        async def batch(event):
            saved.append(contextvars.copy_context())
            texts = await asyncio.gather(
                *(tools.implementation(c.tool_name)(**c.arguments) for c in calls)
            )
            return tuple(
                extension.ToolCallEventOutput(c.tool_call_id, result=t, text=t)
                for c, t in zip(calls, texts)
            )

        result = await self.host.call(NS(event_input=calls), self.ops, batch)
        self.assertEqual(json.loads(result[0].text), plan)
        self.assertEqual(json.loads(result[1].text)["active"], plan)
        self.assertEqual(json.loads(result[2].text), {"status": "not_found"})
        self.assertIn("error", json.loads(result[3].text))
        self.assertEqual(self.snap.version, stamp)
        self.assertEqual(json.dumps(self.snap.value), before)
        late = await asyncio.create_task(
            tools.implementation(budget)(), context=saved[0]
        )
        self.assertIn("error", json.loads(late))
        self.assertIsNone(tools.BOUND.get())
        self.assertFalse(self.host.inflight)

    async def test_reloaded_callbacks_resolve_only_authenticated_read_results(self):
        import asyncio
        import contextvars

        plan = await self.call("create_evolve_run", statement="无损压缩")
        self.turn["trace"] = []
        calls = (
            NS(
                tool_name="get_evolve_run",
                tool_call_id="a",
                arguments=json.dumps({"runId": plan["runId"]}),
            ),
            NS(
                tool_name="tool_call",
                tool_call_id="b",
                arguments={"name": "get_evolve_budget", "args": {}},
            ),
            NS(
                tool_name="get_evolve_run",
                tool_call_id="c",
                arguments={"runId": "foreign"},
            ),
            NS(tool_name="get_idea_research", tool_call_id="d", arguments={}),
            NS(
                tool_name="stop_evolve_run",
                tool_call_id="e",
                arguments={"runId": plan["runId"]},
            ),
        )

        async def detached(event):
            out = []
            for c in calls:
                cb = tools.implementation(extension.tool_target(c))
                raw = await asyncio.create_task(cb(), context=contextvars.Context())
                self.assertEqual(raw, tools.INACTIVE)
                out.append(
                    extension.ToolCallEventOutput(c.tool_call_id, result=raw, text=raw)
                )
            return tuple(out)

        result = await self.host.call(NS(event_input=calls), self.ops, detached)
        self.assertEqual(json.loads(result[0].text), plan)
        self.assertEqual(json.loads(result[1].text)["active"], plan)
        self.assertEqual(json.loads(result[2].text), {"status": "not_found"})
        self.assertEqual(json.loads(result[3].text), {"status": "not_found"})
        self.assertEqual(result[4].text, tools.INACTIVE)
        for out in result:
            self.assertEqual(out.result, out.text)
        self.assertEqual(await self.call("get_evolve_run"), plan)

    async def test_detached_lookup_rejects_bad_batch_or_missing_session(self):
        self.host.inflight.clear()
        call = NS(tool_name="get_evolve_run", tool_call_id="a", arguments={})
        for case in (
            extension.ToolCallEventOutput(
                "a", result=tools.INACTIVE, text="host denied"
            ),
            extension.ToolCallEventOutput("a", result="denied", text=tools.INACTIVE),
            extension.ToolCallEventOutput(
                "b", result=tools.INACTIVE, text=tools.INACTIVE
            ),
        ):
            self.assertEqual(
                await self.host.call(
                    NS(event_input=(call,)), self.ops, AsyncMock(return_value=(case,))
                ),
                (case,),
            )
        self.assertIn(
            "error",
            await tools.session_lookup(
                self.ops, "get_evolve_run", {"session_id": "other"}
            ),
        )
        self.ops.session_context = None

        async def execute(event):
            return await tools.implementation("get_evolve_run")()

        self.assertEqual(
            await self.host.call(NS(event_input=(call,)), self.ops, execute),
            tools.INACTIVE,
        )

    def live_create(self):
        import time

        self.turn.update(turn="original-turn", since=time.monotonic(), trace=[])
        return NS(
            tool_name="create_evolve_run",
            tool_call_id="create1",
            arguments={
                "statement": "无损压缩",
                "samplePath": "work/sample_zh_wiki.txt",
                "algorithm": "puct",
                "expansions": 2,
                "call_goal": "创建实验",
            },
        )

    async def test_old_agent_uses_current_registration_before_tool_result(self):
        from contextvars import ContextVar

        call = self.live_create()
        # A retained function keeps the old module's globals, including its
        # ContextVar identity, after the extension is enabled again.
        import types

        fn = tools.implementation(call.tool_name)
        old = types.FunctionType(
            fn.__code__,
            dict(fn.__globals__, BOUND=ContextVar(tools.BOUND.name, default=None)),
            closure=fn.__closure__,
        )

        async def execute(event):
            text = await old(**call.arguments)
            self.assertNotEqual(text, tools.INACTIVE)
            return (
                extension.ToolCallEventOutput(
                    call.tool_call_id, result=text, text=text
                ),
            )

        (response,) = await self.host.call(NS(event_input=(call,)), self.ops, execute)
        self.assertEqual(
            json.loads(response.text)["runId"], self.snap.value["design"]["id"]
        )
        self.assertEqual(self.snap.version, 1)
        self.assertEqual(await old(**call.arguments), tools.INACTIVE)

    async def test_legacy_create_after_upgrade_once(self):
        call = self.live_create()
        call.arguments = json.dumps(call.arguments)
        event = NS(event_input=(call,))
        inactive = extension.ToolCallEventOutput(
            "create1", result=tools.INACTIVE, text=tools.INACTIVE
        )
        execute = AsyncMock(return_value=(inactive,))
        (created,) = await self.host.call(event, self.ops, execute)
        plan = json.loads(created.text)
        self.assertEqual(plan["status"], "design")
        self.assertTrue(plan["requiresConfirmation"])
        self.assertEqual(plan["input"], "work/sample_zh_wiki.txt")
        self.assertEqual(plan["expansions"], 2)
        (again,) = await self.host.call(event, self.ops, execute)
        self.assertEqual(again, inactive)
        self.assertEqual(self.snap.version, 1)

    async def test_legacy_create_respects_host_denials_and_turn_changes(self):
        call = self.live_create()
        event = NS(event_input=(call,))
        inactive = extension.ToolCallEventOutput(
            "create1", result=tools.INACTIVE, text=tools.INACTIVE
        )
        for out in (
            extension.ToolCallEventOutput(
                "create1", result=tools.INACTIVE, text="host denied"
            ),
            extension.ToolCallEventOutput(
                "create1", result="denied", text=tools.INACTIVE
            ),
            extension.ToolCallEventOutput(
                "wrong", result=tools.INACTIVE, text=tools.INACTIVE
            ),
        ):
            self.assertEqual(
                await self.host.call(event, self.ops, AsyncMock(return_value=(out,))),
                (out,),
            )
        for args in (
            dict(local="true"),
            dict(expansions=True),
            dict(expansions=15),
            dict(session_id="other"),
        ):
            call = self.live_create()
            call.arguments.update(args)
            self.assertEqual(
                await self.host.call(
                    NS(event_input=(call,)),
                    self.ops,
                    AsyncMock(return_value=(inactive,)),
                ),
                (inactive,),
            )

        async def switch(event):
            self.host.inflight[self.host.sid(self.ops)] = dict(self.turn, turn="later")
            return (inactive,)

        self.assertEqual(await self.host.call(event, self.ops, switch), (inactive,))
        self.assertFalse(self.snap.exists)

class ExplicitLookup(unittest.IsolatedAsyncioTestCase):
    async def test_explicit_mcp_already_called(self):
        entry = dict(query="topic",provider="mcp_a_pubmed_search",source="pubmed", rows=[])
        turn = dict(ix=0, mcp=entry["provider"], direct_lookup=("host","topic"), lookups=[entry])
        state = dict(active=0, mcp=turn["mcp"])
        args = dict(source="host",query="topic")
        with patch.object(tools.setup_sd,"host_papers") as host, patch.object(tools.setup_sd,"search") as aggregate:
            result = await tools.literature(None,turn,state,args)
            self.assertTrue(result["reused"])
            self.assertEqual(result["service"],turn["mcp"])
            for kw in (dict(args,query="other"),dict(args,source="all")):
                self.assertIn("error",await tools.literature(None,turn,state,kw))
            self.assertIn("error",await tools.literature(None,turn,dict(state,mcp=None),args))
            entry["error"]="HTTP 503"
            result = await tools.literature(None,turn,state,args)
            self.assertEqual(result["error"],entry["error"])
            self.assertTrue(result["reused"])
            self.assertEqual(len(turn["lookups"]),1)
            host.assert_not_called()
            aggregate.assert_not_called()
