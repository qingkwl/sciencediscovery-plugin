"""Regression cases for clean startup, package isolation and measured inputs."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from contextlib import asynccontextmanager

base = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(base))
from package.plugins.research import (
    runtime_env as env,
    setup_sd as sd,
    experiment,
    programs,
    codec,
)
from package.plugins.research.sciencediscovery_evolve.vendor.idea_tree.research import (
    validate_result,
)


class Installation(unittest.TestCase):
    def test_existing_runtime_needs_no_install(self):
        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(env, "works", return_value=True),
            patch.object(env, "run") as run,
        ):
            self.assertEqual(env.prepare(Path(root)), "host")
            run.assert_not_called()

    def test_missing_runtime_only_installs_private_wheels(self):
        with tempfile.TemporaryDirectory() as root:
            directory = env.directory(Path(root), sys.executable)
            directory.mkdir(parents=True)
            with (
                patch.object(env, "works", side_effect=[False, True, True]),
                patch.object(env, "run", return_value=True) as run,
            ):
                self.assertEqual(env.prepare(Path(root)), "private")
                self.assertEqual(env.prepare(Path(root)), "private")
                installs = [
                    x.args[0] for x in run.call_args_list if "install" in x.args[0]
                ]
                self.assertEqual(len(installs), 1)
                self.assertEqual(installs[0][0], str(env.interpreter(directory)))
                for flag in ("--require-hashes", "--only-binary=:all:", "--isolated"):
                    self.assertIn(flag, installs[0])

    def test_failed_install_never_marks_ready(self):
        with tempfile.TemporaryDirectory() as root:
            directory = env.directory(Path(root), sys.executable)
            directory.mkdir(parents=True)
            with (
                patch.object(env, "works", return_value=False),
                patch.object(env, "run", side_effect=[True, True, True, False]),
            ):
                with self.assertRaisesRegex(RuntimeError, "wheels"):
                    env.prepare(Path(root))
            self.assertFalse((directory / ".verified").exists())

    def test_blank_weakness_only_for_exploration(self):
        item = dict(
            parentId="ROOT",
            hypothesis="H",
            targetedWeakness="",
            explorationType="explore",
        )
        result = validate_result(
            "ideate", dict(reason="first", candidates=[item]), set()
        )
        self.assertNotIn("targetedWeakness", result["candidates"][0])
        with self.assertRaises(ValueError):
            validate_result(
                "ideate",
                dict(
                    reason="next",
                    candidates=[
                        dict(item, explorationType="exploit", targetedWeakness="")
                    ],
                ),
                set(),
            )


class Bootstrap(unittest.IsolatedAsyncioTestCase):
    async def test_check_runs_all_engines_but_no_experiment(self):
        calls = []

        async def rpc(method, args):
            if method == "mcp_app.list_tools":
                return dict(
                    tools=[
                        dict(name=n)
                        for n in (
                            "engine_status",
                            "evolve_run",
                            "idea_tree_run",
                            "task_step",
                            "memory_graph",
                            "python_run",
                            "evolve_probe",
                        )
                    ]
                )
            self.assertEqual(args["tool"], "engine_status")
            name = args["arguments"]["algorithm"]
            calls.append(name)
            version = json.loads((sd.PACKAGE / "manifest.json").read_text())["package"][
                "version"
            ]
            return dict(
                structuredContent=dict(algorithm=name, ready=True, version=version)
            )

        self.assertIn("就绪", await sd.health(rpc, "sdresearch"))
        self.assertEqual(calls, ["puct", "openevolve", "idea-tree"])

    async def test_old_health_cannot_mask_live_failure(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(sd, "STAMP", Path(tmp) / "status.json"),
            patch.object(sd, "STATE_DIR", Path(tmp)),
        ):
            sd.publish(dict(runtime="host", sdresearch="connected", failed=[]))
            with (
                patch.object(
                    sd.runtime_env, "prepare", side_effect=RuntimeError("wheels")
                ),
                patch.object(sd, "import_resources", AsyncMock()) as start,
            ):
                await sd.provision()
                self.assertEqual(sd.report()["failed"], ["runtime"])
                self.assertNotIn("sdresearch", sd.report())
                start.assert_not_awaited()

    async def test_disabled_never_reconnected(self):
        async def rpc(method, args):
            if method == "mcp.list":
                return dict(items=[dict(name="sdresearch", enabled=False)])
            self.assertEqual(method, "mcp.show")
            return dict(item=dict(enabled=False, connection_state="disconnected"))

        self.assertFalse(await sd.ready_server(rpc, "sdresearch", provision=True))

    async def test_stale_worker_checked_before_submission(self):
        @asynccontextmanager
        async def fresh():
            yield "current"

        with (
            patch.object(
                sd,
                "check_tools",
                AsyncMock(side_effect=[sd.StaleWorker("old"), "verified"]),
            ),
            patch.object(sd, "ready_server", AsyncMock(return_value=True)),
            patch.object(sd, "fresh_research", fresh),
        ):
            self.assertIn("verified", await sd.health("old", "sdresearch"))

    async def test_no_project_data_no_score(self):
        s = dict(active=0, mode="off", branches=[dict(name="q", notes=[])])
        d = experiment.create(s, "无损压缩")
        with self.assertRaises(programs.ExperimentError):
            await experiment.samples(None, d)
        await experiment.forward(d, None)
        self.assertTrue(experiment.summary(d)["needsInput"])
        self.assertNotIn("probe", d)
        self.assertNotIn("versions", s)
        with self.assertRaises(ValueError):
            codec.corpus(None)

    async def test_custom_script_result_reports_real_holdout(self):
        s = dict(active=0, mode="off", branches=[dict(name="q", notes=[])])
        d = experiment.create(s, "experiment.json")
        d.update(
            kind="program",
            status="done",
            input="experiment.json",
            job=dict(
                nodes=[{}, {}],
                test=[2.5, 2.7],
                metric="mae",
                direction="minimize",
                files={"a.py": "sha"},
            ),
        )
        summary = experiment.summary(d)
        self.assertEqual(
            summary["holdout"],
            dict(metric="mae", direction="minimize", baseline=2.5, winner=2.7),
        )
        self.assertEqual(summary["files"], {"a.py": "sha"})


class WorkerDiagnostics(unittest.IsolatedAsyncioTestCase):
    async def test_incomplete_candidates_are_never_evaluated(self):
        from types import SimpleNamespace
        from package.plugins.research import runtime_client as rt

        for reason, content in [("length", ""), ("max_tokens", "def score(): return 1")]:
            model = AsyncMock()
            model.invoke.return_value = SimpleNamespace(content=content, finish_reason=reason)
            with self.assertRaisesRegex(programs.ExperimentError, "输出上限"):
                await rt.model_answer(model, [])
            model.invoke.assert_awaited_once()

    async def test_evolve_code_budget_only_for_generated_programs(self):
        from package.plugins.research import runtime_client as rt

        with patch.object(rt.assist, "configured_model") as make, patch.object(
            rt, "run", AsyncMock(return_value={})
        ) as run:
            for kind in ("program", "text", "codec"):
                plan = dict(kind=kind, model="session")
                await rt.evolve(plan, [], None, None)
                make.assert_called_once_with("session", program=kind == "program")
                make.reset_mock()
            await rt.evolve(dict(kind="program", local=True), [], None, None)
            make.assert_not_called()
            self.assertIsNone(run.await_args.args[2])

    async def test_program_waiting_never_creates_a_score(self):
        import threading
        from package.plugins.research import runtime_client as rt

        @asynccontextmanager
        async def channel(*args):
            yield object()

        events = []
        async def emit(record):
            events.append(record)

        responses = [
            dict(status="running", progress=[dict(index=0)], requests={"a": ["private"]}),
            dict(status="done", progress=[dict(index=1, score=0.5)], result={"ok": True, "runtimeVersion": rt.engines.VERSION}),
        ]
        with patch.object(rt, "transport", channel), patch.object(
            rt, "submit", AsyncMock(return_value=dict(job="one"))
        ), patch.object(rt, "call", AsyncMock(side_effect=responses)), patch.object(
            rt, "model_answer", AsyncMock(return_value=dict(content="private"))
        ):
            await rt.run_job("evolve_run", dict(plan=dict(kind="program", rounds=1)),
                             object(), emit, threading.Event())
        self.assertEqual(len(events), 4)
        self.assertNotIn("private", str(events))
        d = dict(status="running", step=4, algorithm="puct", progress=[], kind="program",
                 rounds=1, objective="integrate", id="test")
        for record in events[:2]:
            experiment.record_progress(d, record)
        self.assertIn("等待模型", experiment.describe(d))
        self.assertEqual(experiment.summary(d)["evaluated"], 0)
        self.assertEqual(experiment.summary(d)["pendingModel"]["number"], 1)
        experiment.record_progress(d, events[2])
        self.assertIn("等待评估", experiment.describe(d))
        self.assertEqual(experiment.summary(d)["evaluated"], 0)
        for status in ("cancelled", "failed"):
            self.assertNotIn("pendingModel", experiment.summary(dict(d, status=status)))
        experiment.record_progress(d, events[3])
        self.assertNotIn("pendingModel", experiment.summary(d))
        self.assertEqual(experiment.summary(d)["evaluated"], 1)
        failed = dict(d, status="failed", error="模型达到输出上限。")
        self.assertIn("已评估 1 / 1 个新候选，未生成成果", experiment.describe(failed))
        self.assertIn("第一步", experiment.describe(failed))

    async def test_timeout_identifies_model_not_gateway(self):
        from package.plugins.research import runtime_client as rt

        model = AsyncMock()
        model.invoke.side_effect = TimeoutError("do not echo provider data")
        with self.assertRaisesRegex(programs.ExperimentError, "模型回复超时") as err:
            await rt.model_answer(model, [])
        self.assertNotIn("provider", str(err.exception))

    async def test_wrapped_provider_status_never_exposes_body(self):
        from package.plugins.research import runtime_client as rt

        err = RuntimeError("private message")
        err.__cause__ = RuntimeError("private url")
        err.__cause__.status_code = 402
        self.assertIn("计费", rt.model_failure(err))
        self.assertNotIn("private", rt.model_failure(err))
        err.__cause__.status_code = 429
        self.assertIn("429", rt.model_failure(err))
        self.assertNotIn("private", rt.model_failure(err))
        err.__cause__.status_code = 401
        self.assertIn("鉴权", rt.model_failure(err))

    async def test_empty_model_output_has_no_fallback(self):
        from package.plugins.research import runtime_client as rt

        model = AsyncMock()
        model.invoke.return_value.content = " "
        with self.assertRaisesRegex(programs.ExperimentError, "正文"):
            await rt.model_answer(model, [])

    async def test_only_older_plugin_workers_are_migrated(self):
        root = Path("/tmp/science.discovery.native")
        script = root / "0.9.27/plugins/research/literature/server.py"
        with patch.object(sd, "SCRIPT", script):
            for version, allowed in (("0.9.25", True), ("0.9.26", True),
                                     ("0.9.27", False), ("0.9.28", False),
                                     ("0.9.02", False), ("other", False)):
                args = ["-I", str(script).replace("0.9.27", version)]
                entry = dict(transport="stdio", command=sys.executable, args=args)
                self.assertEqual(sd.owned_prior(entry), allowed)

    async def test_host_usage_object_and_dict(self):
        from types import SimpleNamespace
        from package.plugins.research import runtime_client as rt
        from openjiuwen.core.foundation.llm.schema.message import UsageMetadata

        for usage in (UsageMetadata(total_tokens=56), {"total_tokens": 56}, None):
            model = AsyncMock()
            model.invoke.return_value = SimpleNamespace(content="{}", usage_metadata=usage)
            self.assertEqual(
                await rt.model_answer(model, []),
                {"content": "{}", "tokens": 56 if usage else None},
            )

    def test_concurrent_failure_uses_failed_role_not_last_activity(self):
        from package.plugins.research import ideas

        recent = [
            dict(role="design", status="failed", nodeId="2", error="PRIVATE"),
            dict(role="aggregate", status="completed", nodeId="3"),
        ]
        note = ideas.interruption("aggregate", recent)
        self.assertIn("节点 2 研究设计", note)
        self.assertNotIn("综合评估", note)
        self.assertNotIn("PRIVATE", note)


class NumericalRuntime(unittest.TestCase):
    def test_diagnostic_never_exposes_pip_output(self):
        for log, code in (
            ("ERROR: ProxyError https://private.example/a", "proxy"),
            ("ERROR: Could not install packages due to an OSError: Missing dependencies for SOCKS support.", "socks"),
            ("Using SOCKS proxy for pip download", "socks"),
            ("CERTIFICATE_VERIFY_FAILED", "certificate"),
            ("Temporary failure resolving", "network"),
            ("No matching distribution found", "wheel"),
            ("packages do not match the hashes", "hash"),
            ("No space left on device", "disk"),
        ):
            self.assertEqual(env.classify(log), code)
            message = env.explain(RuntimeError(code))
            self.assertIn(code, message)
            self.assertNotIn("private.example", message)
        self.assertNotIn("private.example", env.explain(RuntimeError("https://private.example")))

    def test_manual_reuse_requires_marker_and_live_self_check(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            manual = env.manual_directory(root)
            manual.mkdir(parents=True)
            self.assertNotEqual(env.selected_dataset(root), manual)
            (manual / ".verified").touch()
            with patch.object(env, "works", return_value=True) as check, patch.object(env, "prepare") as auto:
                self.assertEqual(env.prepare_dataset(root), env.interpreter(manual))
                check.assert_called_once_with(env.interpreter(manual), dataset=True)
                auto.assert_not_called()
            with patch.object(env, "works", return_value=False), patch.object(env, "prepare") as auto:
                self.assertNotEqual(env.prepare_dataset(root), env.interpreter(manual))
                auto.assert_called_once_with(root, dataset=True)

    def test_offline_locked_install(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            env.manual_directory(root).mkdir(parents=True)
            with patch.object(env, "works", return_value=True), patch.object(env, "run", return_value=True) as run:
                env.prepare(root, dataset=True, manual=True, wheelhouse=root)
            cmd = next(x.args[0] for x in run.call_args_list if "install" in x.args[0])
            self.assertNotIn("--index-url", cmd)
            for option in ("--no-index","--find-links","--require-hashes","--only-binary=:all:",str(env.DATA_LOCK)):
                self.assertIn(option, cmd)


class NumericalUi(unittest.IsolatedAsyncioTestCase):
    async def test_status_is_rendered_in_the_same_handler(self):
        from package.plugins.research import runtime_client as rc
        states = []
        async def render():
            states.append(rc.numerical_status()[1])
        for error in (None, programs.ExperimentError("offline")):
            states.clear()
            with patch.object(rc, "prepare_numerical", side_effect=error) as check:
                await rc.check_numerical(render)
                check.assert_awaited_once()
                self.assertEqual(states, [True, False])


class SocksPreset(unittest.TestCase):
    """SOCKS proxies need PySocks before pip runs; lock, offline list and wheel must pin one artifact (E8)."""

    DIGEST = "2725bd0a9925919b9b51739eea5f9e2bae91e83288108a9ad338b2e3a4435ee5"
    WHEEL = "PySocks-1.7.1-py3-none-any.whl"

    def test_socks_preset_matches_locks_and_wheels(self):
        lock = (base / "package/plugins/research/runtime-requirements.txt").read_text(encoding="utf-8")
        self.assertIn("pysocks==1.7.1", lock)
        self.assertIn("--hash=sha256:" + self.DIGEST, lock)
        wheels = json.loads((base / "offline-wheels.json").read_text(encoding="utf-8"))
        digest = wheels["common"].get(self.WHEEL)
        self.assertEqual(digest, self.DIGEST)
        hashes = "".join(
            (base / "package/plugins/research" / f"{key}-requirements.txt").read_text(encoding="utf-8")
            for key in ("runtime", "dataset")
        )
        self.assertIn("sha256:" + digest, hashes)

    def test_socks_vendored_wheel_is_pinned_and_package_safe(self):
        import hashlib
        import zipfile
        wheel = base / "package/plugins/research/wheels" / self.WHEEL
        self.assertTrue(wheel.is_file())
        self.assertEqual(hashlib.sha256(wheel.read_bytes()).hexdigest(), self.DIGEST)
        with zipfile.ZipFile(wheel) as z:
            names = z.namelist()
        self.assertIn("socks.py", names)
        for name in names:
            self.assertFalse(".data/" in name or name.endswith(".pth"), name)
        build = (base / "build.py").read_text(encoding="utf-8")
        self.assertIn('".whl"', build)

    def test_socks_explain_offers_http_proxy_or_offline(self):
        self.assertEqual(env.classify("Missing dependencies for SOCKS support."), "socks")
        self.assertEqual(env.classify("ERROR: ProxyError https://private.example/a"), "proxy")
        message = env.explain(RuntimeError("socks"))
        self.assertIn("socks", message)
        self.assertIn("HTTP 代理", message)
        self.assertIn("离线依赖包", message)
        self.assertNotIn("private.example", message)

    @staticmethod
    def _run(calls, present=False):
        def fake(cmd, limit=30):
            calls.append(list(cmd))
            if "-c" in cmd and "import socks" in cmd:
                return present
            return True

        return fake

    def test_prepare_presets_socks_before_pip(self):
        import os
        for proxy in ("HTTPS_PROXY", "ALL_PROXY"):
            with tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                env.directory(root, sys.executable).mkdir(parents=True)
                calls = []
                preset = []
                def install(envdir, preset=preset, calls=calls):
                    preset.append(True)
                    calls.append(["install_socks"])
                with patch.dict(os.environ, {proxy: "socks5://127.0.0.1:1080"}, clear=True), \
                     patch.object(env, "works", side_effect=[False, True]), \
                     patch.object(env, "run", side_effect=self._run(calls)), \
                     patch.object(env, "install_socks", side_effect=install) as socks:
                    self.assertEqual(env.prepare(root), "private")
                socks.assert_called_once()
                positions = [i for i, c in enumerate(calls) if "install_socks" in c]
                pip = next(i for i, c in enumerate(calls) if "install" in c and "--require-hashes" in c)
                self.assertEqual(len(positions), 1)
                self.assertLess(positions[0], pip)

    def test_prepare_skips_socks_when_present_or_unproxied_or_offline(self):
        import os
        cases = [
            ({"HTTPS_PROXY": "socks5://127.0.0.1:1080"}, True, False, None),
            ({"HTTPS_PROXY": "http://127.0.0.1:7890"}, False, False, None),
            ({"HTTPS_PROXY": "socks5://127.0.0.1:1080"}, False, True, True),
        ]
        for environ, socks_present, manual, wheelhouse in cases:
            with tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                env.directory(root, sys.executable).mkdir(parents=True)
                env.manual_directory(root).mkdir(parents=True)
                calls = []
                extra = {}
                if wheelhouse:
                    extra = dict(dataset=True, manual=True, wheelhouse=root)
                with patch.dict(os.environ, environ, clear=True), \
                     patch.object(env, "works", side_effect=[True] if manual else [False, True]), \
                     patch.object(env, "run", side_effect=self._run(calls, socks_present)), \
                     patch.object(env, "install_socks") as socks:
                    env.prepare(root, **extra)
                socks.assert_not_called()

    def test_install_socks_extracts_verified_wheel(self):
        import subprocess
        import sys as _sys
        with tempfile.TemporaryDirectory() as folder:
            envdir = Path(folder) / "venv"
            target = envdir / "lib" / f"python{_sys.version_info[0]}.{_sys.version_info[1]}" / "site-packages"
            target.mkdir(parents=True)
            env.install_socks(envdir)
            self.assertTrue((target / "socks.py").is_file())
            probe = subprocess.run(
                [_sys.executable, "-I", "-c",
                 "import sys; sys.path.insert(0, sys.argv[1]); import socks; print(socks.PROXY_TYPE_SOCKS5)",
                 str(target)],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(probe.returncode, 0, probe.stderr)

    def test_bad_or_missing_socks_wheel_fails_closed(self):
        import os
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            missing = root / "missing.whl"
            bad = root / "bad.whl"
            bad.write_bytes(b"not a wheel")
            for wheel in (missing, bad):
                calls = []
                with patch.dict(os.environ, {"HTTPS_PROXY": "socks5://127.0.0.1:1080"}, clear=True), \
                     patch.object(env, "works", side_effect=[False, True]), \
                     patch.object(env, "run", side_effect=self._run(calls)), \
                     patch.object(env, "SOCKS_WHEEL", wheel):
                    with self.assertRaisesRegex(RuntimeError, "^socks$"):
                        env.prepare(root)
                self.assertFalse((env.directory(root, sys.executable) / ".verified").exists())

    def test_run_passes_all_proxy_without_leaking_others(self):
        import os
        import subprocess
        seen = {}
        def fake(cmd, env=None, **kwargs):
            seen.update(env)
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")
        environ = {
            "ALL_PROXY": "socks5://127.0.0.1:1080",
            "all_proxy": "socks5://127.0.0.1:1080",
            "HTTPS_PROXY": "http://127.0.0.1:7890",
            "NO_PROXY": "localhost",
            "PIP_INDEX_URL": "https://private.example/simple",
            "PYTHONPATH": "/tmp/private",
            "OPENAI_API_KEY": "private",
        }
        with patch.dict(os.environ, environ, clear=True), \
             patch.object(env.subprocess, "run", side_effect=fake):
            self.assertTrue(env.run(["true"]))
        self.assertEqual(seen.get("ALL_PROXY"), "socks5://127.0.0.1:1080")
        self.assertEqual(seen.get("all_proxy"), "socks5://127.0.0.1:1080")
        self.assertEqual(seen.get("HTTPS_PROXY"), "http://127.0.0.1:7890")
        self.assertEqual(seen.get("NO_PROXY"), "localhost")
        self.assertEqual(seen.get("PIP_CONFIG_FILE"), os.devnull)
        for blocked in ("PIP_INDEX_URL", "PYTHONPATH", "OPENAI_API_KEY"):
            self.assertNotIn(blocked, seen)
