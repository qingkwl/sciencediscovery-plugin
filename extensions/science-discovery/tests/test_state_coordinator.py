"""Host state versions, migration chain and write coordination.

Ported from the original packages/context/src/state-coordinator.test.ts.
"""
import copy
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from openjiuwen.core.extension.data.state_models import StateSnapshot
from package.plugins.research import extension as ui, recovery


class StateVersion(unittest.TestCase):
    def test_legacy_state_is_upgraded_without_mutating_the_source_snapshot(self):
        legacy = dict(
            active=0, mode="tree", branches=[dict(name="Q", notes=[])],
            design=dict(id="d", status="cancelled", pendingModel={"phase": "model"}, step=1),
        )
        snapshot = NS(exists=True, version=2, value=legacy)
        restored = ui.unpack(snapshot)
        self.assertEqual(restored["schemaVersion"], recovery.SCHEMA_VERSION)
        self.assertNotIn("pendingModel", restored["design"])
        self.assertNotIn("schemaVersion", legacy)
        self.assertIn("pendingModel", legacy["design"])
        fresh = ui.unpack(NS(exists=False))
        self.assertEqual(fresh["schemaVersion"], recovery.SCHEMA_VERSION)

    def test_downgrade_and_invalid_versions_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "downgrade|不支持的状态版本"):
            recovery.migrate_state({"schemaVersion": 2}, target=1)
        for bad in (0, -1, True, "1", 1.5, None, {}):
            with self.assertRaisesRegex(ValueError, "Invalid state schema version"):
                recovery.migrate_state({"schemaVersion": bad})
        for target in (0, -1, True, "1", 1.5):
            with self.assertRaisesRegex(ValueError, "Invalid state schema version"):
                recovery.migrate_state({"schemaVersion": 1}, target=target)

    def test_missing_step_and_non_json_results_are_reported(self):
        with self.assertRaisesRegex(ValueError, "Missing state migration: research@0"):
            recovery.migrate_state({}, target=1, migrations={})
        with self.assertRaisesRegex(ValueError, "Missing state migration: research@1"):
            recovery.migrate_state({"schemaVersion": 1}, target=2, migrations={})
        cases = (
            lambda s: None,
            lambda s: [],
            lambda s: dict(s, bad=float("nan")),
            lambda s: dict(s, bad=float("inf")),
        )
        for step in cases:
            with self.assertRaisesRegex(ValueError, "JSON"):
                recovery.migrate_state({"schemaVersion": 1}, target=2, migrations={1: step})

    def test_each_declared_step_advances_and_keeps_the_source(self):
        source = {"schemaVersion": 1, "n": 1}
        result = recovery.migrate_state(source, target=3, migrations={
            1: lambda s: dict(s, n=s["n"] + 1),
            2: lambda s: dict(s, n=s["n"] * 10),
        })
        self.assertEqual((result["schemaVersion"], result["n"]), (3, 20))
        self.assertEqual(source, {"schemaVersion": 1, "n": 1})

    def test_unpack_rejects_a_newer_schema_version(self):
        with self.assertRaisesRegex(ValueError, "不支持的状态版本"):
            ui.unpack(NS(exists=True, version=1, value={"schemaVersion": 2, "mode": "tree"}))


class StateWriteHost(unittest.IsolatedAsyncioTestCase):
    async def test_put_stamps_schema_version_even_for_legacy_saved_data(self):
        class Host:
            def __init__(self):
                self.snap = StateSnapshot(False)

            async def get(self, ref):
                return StateSnapshot(self.snap.exists, copy.deepcopy(self.snap.value), self.snap.version)

            async def set(self, ref, value, *, expected_version):
                if expected_version != self.snap.version:
                    return NS(is_set=False)
                self.snap = StateSnapshot(True, copy.deepcopy(value), self.snap.version + 1)
                return NS(is_set=True)

        host = Host()
        ops = NS(session_context=NS(session_id="test", metadata={"user_id": "id"}),
                 state=NS(get=host.get, set=host.set))
        state = {"active": 0, "mode": "tree", "branches": [{"name": "Q", "notes": []}]}
        with tempfile.TemporaryDirectory() as root, patch.object(
                recovery.setup_sd, "STATE_DIR", Path(root)):
            await recovery.put(ops, ui.STATE, state, expected_version=0)
            self.assertEqual(host.snap.value["schemaVersion"], recovery.SCHEMA_VERSION)
            self.assertEqual(state["schemaVersion"], recovery.SCHEMA_VERSION)
            self.assertEqual(recovery.clean(state)["schemaVersion"], recovery.SCHEMA_VERSION)
            host.snap = StateSnapshot(False)
            restored = await recovery.get(ops, ui.STATE)
            self.assertEqual(restored.value["schemaVersion"], recovery.SCHEMA_VERSION)


class CaptureState(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        patcher = patch.object(recovery.setup_sd, "STATE_DIR", Path(root.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    def ops(self, snapshot):
        return NS(session_context=NS(session_id="test", metadata={"user_id": "id"}),
                  state=NS(get=AsyncMock(return_value=snapshot)))

    async def test_capture_binds_revision_and_deep_copies_the_value(self):
        original = {"active": 0, "mode": "tree", "branches": [{"name": "Q", "notes": []}]}
        snapshot = StateSnapshot(True, original, 7)
        ops = self.ops(snapshot)
        captured = await recovery.capture(ops, ui.STATE)
        self.assertEqual(captured["revision"], "7")
        self.assertEqual(captured["value"], original)
        captured["value"]["branches"][0]["notes"].append("changed")
        self.assertEqual(original["branches"][0]["notes"], [])
        self.assertEqual(snapshot.value["branches"][0]["notes"], [])

    async def test_capture_of_a_missing_state_keeps_revision_zero(self):
        ops = self.ops(StateSnapshot(False))
        captured = await recovery.capture(ops, ui.STATE)
        self.assertEqual(captured, {"revision": "0", "value": None})


class Revision(unittest.IsolatedAsyncioTestCase):
    def test_revision_is_version_and_canonical_sha256(self):
        import hashlib
        import json
        value = {"b": 1, "a": "雪"}
        canonical = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        expected = "3:" + hashlib.sha256(canonical.encode()).hexdigest()
        self.assertEqual(recovery.revision(3, value), expected)
        self.assertEqual(recovery.revision(3, {"a": "雪", "b": 1}), expected)
        self.assertNotEqual(recovery.revision(4, value), expected)
        self.assertNotEqual(recovery.revision(3, {"a": "雪", "b": 2}), expected)

    async def test_graph_probe_verdict_uses_the_shared_revision(self):
        from package.plugins.research import memory
        ops = NS(session_context=NS(session_id="g", metadata={"user_id": "u"}))
        plugin = ui.Research()
        state = ui.unpack(NS(exists=False))
        state["branches"][0]["notes"] = ["证据"]
        state_snap = StateSnapshot(True, state, 4)
        pref_ref = ui.graph_setting(ops)
        pref_snap = StateSnapshot(False, None, 0)

        async def get(ref):
            return pref_snap if ref.key == pref_ref.key else state_snap

        ops = NS(session_context=ops.session_context, state=NS(get=get))
        plugin.render_targets = AsyncMock()
        with patch.object(ui.runtime_client, "one", AsyncMock(return_value={
                "nodes": [{"id": "n"}], "edges": []})):
            await plugin.graph_control(ops, "graph_probe")
        check = plugin.graph_checks[plugin.sid(ops)]
        expected = recovery.revision(0, memory.snapshot(ui.unpack(state_snap)))
        self.assertEqual(check[0], expected)
        self.assertTrue(check[0].startswith("0:"))
        self.assertIn("1 个节点", str(check[1]))


class Mutation(unittest.IsolatedAsyncioTestCase):
    def host(self, value, version=1):
        class Host:
            def __init__(self, snap):
                self.snap = snap
                self.gets = 0
                self.set_calls = 0
                self.write = None

            async def get(self, ref):
                self.gets += 1
                return StateSnapshot(
                    self.snap.exists, copy.deepcopy(self.snap.value), self.snap.version)

            async def set(self, ref, value, *, expected_version):
                self.set_calls += 1
                if self.write:
                    return self.write(self, ref, value, expected_version)
                if expected_version != self.snap.version:
                    return NS(is_set=False)
                self.snap = StateSnapshot(True, copy.deepcopy(value), self.snap.version + 1)
                return NS(is_set=True, version=self.snap.version)

        snapshot = StateSnapshot(value is not None, copy.deepcopy(value), version)
        host = Host(snapshot)
        ops = NS(session_context=NS(session_id="mutation", metadata={"user_id": "id"}),
                 state=NS(get=host.get, set=host.set))
        return host, ops

    async def test_mutate_retries_conflicts_and_reapplies_to_fresh_state(self):
        value = {"active": 0, "mode": "tree", "branches": [{"name": "Q", "notes": []}]}
        host, ops = self.host(value)

        def contend(host, ref, proposal, expected_version):
            if host.set_calls == 1:
                newer = copy.deepcopy(host.snap.value)
                newer["branches"][0]["notes"].append("并发写入")
                host.snap = StateSnapshot(True, newer, host.snap.version + 1)
                return NS(is_set=False)
            if expected_version != host.snap.version:
                return NS(is_set=False)
            host.snap = StateSnapshot(True, copy.deepcopy(proposal), host.snap.version + 1)
            return NS(is_set=True, version=host.snap.version)

        host.write = contend
        seen = []

        def add_note(snap):
            seen.append(snap.version)
            fresh = copy.deepcopy(snap.value)
            fresh["branches"][0]["notes"].append("本次更新")
            return fresh

        with tempfile.TemporaryDirectory() as root, patch.object(
                recovery.setup_sd, "STATE_DIR", Path(root)):
            saved = await recovery.mutate(ops, ui.STATE, add_note)
        self.assertEqual(seen, [1, 2])
        self.assertEqual(saved.version, 3)
        self.assertEqual(saved.exists, True)
        self.assertEqual(saved.value["branches"][0]["notes"], ["并发写入", "本次更新"])
        self.assertEqual(saved.value["schemaVersion"], recovery.SCHEMA_VERSION)
        self.assertEqual(host.snap.value["branches"][0]["notes"], ["并发写入", "本次更新"])
        self.assertEqual(host.snap.version, 3)

    async def test_mutate_raises_after_three_conflicts(self):
        value = {"active": 0, "mode": "tree", "branches": [{"name": "Q", "notes": []}]}
        host, ops = self.host(value)
        host.write = lambda host, ref, proposal, expected_version: NS(is_set=False)
        calls = []

        def change(snap):
            calls.append(snap.version)
            return dict(snap.value, page="evolve")

        with self.assertRaisesRegex(RuntimeError, "研究进度已变化，请刷新后重试"):
            await recovery.mutate(ops, ui.STATE, change)
        self.assertEqual(calls, [1, 1, 1])
        self.assertEqual(host.gets, 3)
        self.assertEqual(host.set_calls, 3)
        self.assertEqual(host.snap.version, 1)

    async def test_mutate_aborts_without_writing_when_change_returns_none(self):
        value = {"active": 0, "mode": "tree", "branches": [{"name": "Q", "notes": []}]}
        host, ops = self.host(value, version=5)
        result = await recovery.mutate(ops, ui.STATE, lambda snap: None)
        self.assertIsNone(result)
        self.assertEqual(host.gets, 1)
        self.assertEqual(host.set_calls, 0)
        self.assertEqual(host.snap.value, value)

    async def test_mutate_application_conflict_is_retried_then_reported(self):
        ops = NS(session_context=NS(session_id="test", metadata={"user_id": "id"}))
        ref = ui.graph_setting(ops)
        calls = []

        async def get(ref):
            calls.append("get")
            return StateSnapshot(False, None, 0)

        async def set(ref, value, *, expected_version):
            calls.append(("set", expected_version))
            return NS(is_set=False)

        ops.state = NS(get=get, set=set)
        with self.assertRaisesRegex(RuntimeError, "研究进度已变化，请刷新后重试"):
            await recovery.mutate(ops, ref, lambda snap: {"disabled": True})
        self.assertEqual(calls, ["get", ("set", 0)] * 3)


class WriteCallers(unittest.IsolatedAsyncioTestCase):
    def host(self, value, version=1):
        class Host:
            def __init__(self, snap):
                self.snap = snap
                self.sets = 0
                self.write = None

            async def get(self, ref):
                return StateSnapshot(
                    self.snap.exists, copy.deepcopy(self.snap.value), self.snap.version)

            async def set(self, ref, value, *, expected_version):
                self.sets += 1
                if self.write:
                    return self.write(self, ref, value, expected_version)
                if expected_version != self.snap.version:
                    return NS(is_set=False)
                self.snap = StateSnapshot(True, copy.deepcopy(value), self.snap.version + 1)
                return NS(is_set=True, version=self.snap.version)

        snapshot = StateSnapshot(True, copy.deepcopy(value), version)
        host = Host(snapshot)
        ops = NS(session_context=NS(session_id="write-caller", metadata={"user_id": "id"}),
                 state=NS(get=host.get, set=host.set),
                 ui=NS(render=AsyncMock()))
        return host, ops

    async def test_handle_action_commit_retries_through_mutate(self):
        state = ui.unpack(NS(exists=False))
        state.update(page="tree", mode="tree", preview_link={"path": "outputs/result.csv", "key": "abcd1234"})
        host, ops = self.host(state, version=1)
        receipt = NS(accepted=True)
        plugin = ui.Research()
        event = NS(event_input=NS(
            target=NS(slot_id=ui.BAR, instance_key="mode"), payload={"action_id": "pvdoc_abcd1234"}))
        with patch.object(ui.recovery, "mutate", wraps=recovery.mutate) as mutate:
            result = await plugin.handle(event, ops, AsyncMock(return_value=receipt))
        self.assertIs(result, receipt)
        mutate.assert_awaited_once()
        self.assertEqual(host.snap.version, 2)
        self.assertEqual(host.snap.value["reader"], {"output": "outputs/result.csv"})
        self.assertEqual(host.snap.value["preview_link"],
                         {"path": "outputs/result.csv", "key": "abcd1234"})
        ops.ui.render.assert_awaited_once()

    async def test_handle_main_submit_commits_through_mutate(self):
        state = ui.unpack(NS(exists=False))
        state.update(page="tree", mode="tree")
        host, ops = self.host(state, version=1)
        receipt = NS(accepted=True)
        plugin = ui.Research()
        event = NS(event_input=NS(
            target=NS(slot_id=ui.PANEL, instance_key="notebook"), payload={"action_id": "page_evolve"}))
        with patch.object(ui.recovery, "mutate", wraps=recovery.mutate) as mutate:
            result = await plugin.handle(event, ops, AsyncMock(return_value=receipt))
        self.assertIs(result, receipt)
        mutate.assert_awaited_once()
        self.assertEqual(host.snap.version, 2)
        self.assertEqual(host.snap.value["page"], "evolve")

    async def test_commit_state_rejects_a_stale_snapshot(self):
        state = ui.unpack(NS(exists=False))
        state.update(page="tree", mode="tree")
        stale = copy.deepcopy(state)
        host, ops = self.host(state, version=1)
        newer = dict(copy.deepcopy(state), active=0, page="evolve")
        host.snap = StateSnapshot(True, newer, 2)
        plugin = ui.Research()
        with self.assertRaisesRegex(RuntimeError, "研究进度已变化，请刷新后重试"):
            await plugin.commit_state(ops, NS(exists=True, version=1, value=stale),
                                      dict(stale, page="papers"))
        self.assertEqual(host.sets, 0)
        self.assertEqual(host.snap.value["page"], "evolve")
        self.assertEqual(host.snap.version, 2)

    async def test_pick_off_retries_a_conflicted_exit_through_mutate(self):
        state = ui.unpack(NS(exists=False))
        state.update(page="tree", mode="tree", chat_note="旧提示", chat_target="x",
                     pending={"id": 1})
        host, ops = self.host(state, version=1)

        def conflict_once(host, ref, value, expected_version):
            if host.sets == 1:
                host.snap = StateSnapshot(True, copy.deepcopy(host.snap.value), host.snap.version + 1)
                return NS(is_set=False)
            if expected_version != host.snap.version:
                return NS(is_set=False)
            host.snap = StateSnapshot(True, copy.deepcopy(value), host.snap.version + 1)
            return NS(is_set=True, version=host.snap.version)

        host.write = conflict_once
        receipt = NS(accepted=True)
        plugin = ui.Research()
        event = NS(event_input=NS(
            target=NS(slot_id=ui.BAR, instance_key="mode"), payload={"action_id": "pick_off"}))
        with patch.object(ui.recovery, "mutate", wraps=recovery.mutate) as mutate:
            result = await plugin.handle(event, ops, AsyncMock(return_value=receipt))
        self.assertIs(result, receipt)
        self.assertEqual(mutate.await_count, 1)
        self.assertEqual(host.sets, 2)
        self.assertEqual(host.snap.version, 3)
        self.assertNotIn("chat_note", host.snap.value)
        self.assertNotIn("chat_target", host.snap.value)
        self.assertNotIn("pending", host.snap.value)

    async def test_validate_dataset_change_retries_a_conflicting_probe_write(self):
        from contextlib import asynccontextmanager
        from package.plugins.research import experiment

        plugin = ui.Research()
        plugin.repaint = AsyncMock()
        state = dict(mode="evolve", page="evolve", active=0, branches=[dict(name="Q", notes=[])])
        d = experiment.create(state, "study")
        d.update(kind="program", status="design", step=1, metric="mae", direction="minimize",
                 input="run.json", files=["base.py", "table.csv"], local=True,
                 dataset=dict(rows=400, targetColumn="y", split=dict(
                     rolloutShards=4, gateShards=8, testShards=2, shardRows=10)))
        saved = copy.deepcopy(state)
        version = 1
        writes = 0

        async def get(ref):
            return NS(exists=True, version=version, value=copy.deepcopy(saved))

        async def put(ref, value, *, expected_version):
            nonlocal version, saved, writes
            writes += 1
            if expected_version != version:
                return NS(is_set=False)
            if writes == 2:
                version += 1
                return NS(is_set=False)
            version += 1
            saved = copy.deepcopy(value)
            return NS(is_set=True)

        ops = NS(state=NS(get=get, set=put))

        @asynccontextmanager
        async def transport(*args):
            yield None

        probe = dict(backend="bwrap", value=8)
        with patch.object(ui.recovery, "mutate", wraps=recovery.mutate) as mutate, \
                patch.object(ui.runtime_client, "transport", transport), patch.object(
                ui.runtime_client, "submit", AsyncMock(return_value=probe)), patch.object(
                experiment.programs, "frozen", AsyncMock(return_value=[])):
            reply = await plugin.validate_dataset(ops, state, NS(version=1))
        self.assertEqual(mutate.await_count, 3)
        live = saved["design"]
        self.assertEqual((live["status"], live["step"]), ("design", 2))
        self.assertEqual(live["probe"], probe)
        self.assertEqual(reply, experiment.describe(saved["design"]))
        self.assertGreaterEqual(writes, 4)
