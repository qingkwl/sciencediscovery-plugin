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

    async def test_mutate_rechecks_the_committed_revision_with_capture(self):
        value = {"active": 0, "mode": "tree", "branches": [{"name": "Q", "notes": []}]}
        host, ops = self.host(value, version=1)
        seen = []

        def contend(host, ref, proposal, expected_version):
            if host.set_calls == 1:
                # The write commits at version 2, then another writer replaces
                # it before the post-write capture runs.
                newer = copy.deepcopy(proposal)
                newer["branches"][0]["notes"] = ["外部写入"]
                host.snap = StateSnapshot(True, newer, 3)
                return NS(is_set=True, version=2)
            if expected_version != host.snap.version:
                return NS(is_set=False)
            host.snap = StateSnapshot(True, copy.deepcopy(proposal), host.snap.version + 1)
            return NS(is_set=True, version=host.snap.version)

        host.write = contend

        def add_note(snap):
            seen.append(snap.version)
            fresh = copy.deepcopy(snap.value)
            fresh["branches"][0]["notes"].append("本次更新")
            return fresh

        with tempfile.TemporaryDirectory() as root, patch.object(
                recovery.setup_sd, "STATE_DIR", Path(root)):
            saved = await recovery.mutate(ops, ui.STATE, add_note)
        self.assertEqual(seen, [1, 3])
        self.assertEqual(host.set_calls, 2)
        self.assertEqual(saved.version, 4)
        self.assertEqual(saved.value["branches"][0]["notes"], ["外部写入", "本次更新"])
        self.assertEqual(host.snap.value["branches"][0]["notes"], ["外部写入", "本次更新"])

    async def test_mutate_reports_conflict_when_the_post_write_check_keeps_failing(self):
        value = {"active": 0, "mode": "tree", "branches": [{"name": "Q", "notes": []}]}
        host, ops = self.host(value, version=1)

        def supersede(host, ref, proposal, expected_version):
            committed = host.snap.version + 1
            host.snap = StateSnapshot(True, copy.deepcopy(proposal), committed)
            # Another writer advances the document right after the commit.
            host.snap = StateSnapshot(True, copy.deepcopy(proposal), committed + 1)
            return NS(is_set=True, version=committed)

        host.write = supersede
        with tempfile.TemporaryDirectory() as root, patch.object(
                recovery.setup_sd, "STATE_DIR", Path(root)), patch.object(
                recovery, "capture", wraps=recovery.capture) as captured:
            with self.assertRaises(recovery.StateConflict):
                await recovery.mutate(ops, ui.STATE, lambda snap: dict(copy.deepcopy(snap.value), page="evolve"))
        self.assertEqual(host.set_calls, 3)
        self.assertEqual(captured.await_count, 3)

    async def test_mutate_confirms_the_written_revision_through_capture(self):
        value = {"active": 0, "mode": "tree", "branches": [{"name": "Q", "notes": []}]}
        host, ops = self.host(value, version=1)
        with tempfile.TemporaryDirectory() as root, patch.object(
                recovery.setup_sd, "STATE_DIR", Path(root)), patch.object(
                recovery, "capture", wraps=recovery.capture) as captured:
            saved = await recovery.mutate(
                ops, ui.STATE, lambda snap: dict(copy.deepcopy(snap.value), page="evolve"))
        self.assertEqual(saved.version, 2)
        self.assertEqual(captured.await_count, 1)
        self.assertEqual(captured.await_args.args[1], ui.STATE)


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


class ConflictHandling(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = patch.object(recovery.setup_sd, "STATE_DIR", Path(self.tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    def host(self, value, version=1, session="write-caller"):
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

        host = Host(StateSnapshot(True, copy.deepcopy(value), version))
        ops = NS(session_context=NS(session_id=session, metadata={"user_id": "id"}),
                 state=NS(get=host.get, set=host.set),
                 ui=NS(render=AsyncMock()),
                 session=NS(model=AsyncMock(return_value="m")))
        return host, ops

    @staticmethod
    def conflict_then_ok(times):
        def write(host, ref, value, expected_version):
            if host.sets <= times:
                return NS(is_set=False)
            if expected_version != host.snap.version:
                return NS(is_set=False)
            host.snap = StateSnapshot(True, copy.deepcopy(value), host.snap.version + 1)
            return NS(is_set=True, version=host.snap.version)
        return write

    def test_state_conflict_is_a_runtime_error(self):
        self.assertTrue(issubclass(recovery.StateConflict, RuntimeError))
        self.assertEqual(recovery.CONFLICT_NOTICE, "研究进度已变化，请刷新后重试。")

    async def test_put_conflicts_raise_state_conflict_for_both_scopes(self):
        state = ui.unpack(NS(exists=False))
        host, ops = self.host(state, version=1)
        host.write = lambda host, ref, value, expected_version: NS(is_set=False)
        with self.assertRaises(recovery.StateConflict):
            await recovery.put(ops, ui.STATE, dict(state, page="evolve"), expected_version=1)
        ref = ui.graph_setting(ops)
        with self.assertRaises(recovery.StateConflict):
            await recovery.put(ops, ref, {"disabled": True}, expected_version=0)
        self.assertEqual(host.sets, 2)

    async def test_mutate_and_commit_state_raise_state_conflict_on_exhaustion(self):
        state = ui.unpack(NS(exists=False))
        state.update(page="tree", mode="tree", branches=[{"name": "Q", "notes": []}])
        host, ops = self.host(state, version=1)
        host.write = lambda host, ref, value, expected_version: NS(is_set=False)
        plugin = ui.Research()
        with self.assertRaises(recovery.StateConflict):
            await recovery.mutate(ops, ui.STATE, lambda snap: dict(snap.value, page="evolve"))
        self.assertEqual(host.sets, 3)
        host.snap = StateSnapshot(True, dict(copy.deepcopy(state), page="papers"), 2)
        with self.assertRaises(recovery.StateConflict):
            await plugin.commit_state(
                ops, NS(exists=True, version=1, value=copy.deepcopy(state)),
                dict(copy.deepcopy(state), page="papers"))
        self.assertEqual(host.sets, 3)

    async def test_view_stamp_advances_only_after_a_successful_commit(self):
        state = ui.unpack(NS(exists=False))
        state.update(page="tree", mode="tree", branches=[{"name": "Q", "notes": []}])
        host, ops = self.host(state, version=1, session="view-stamp")
        self.assertIsNone(recovery.view_stamp(ops, ui.STATE))

        saved = await recovery.mutate(
            ops, ui.STATE, lambda snap: dict(copy.deepcopy(snap.value), page="evolve"))
        stamp = recovery.view_stamp(ops, ui.STATE)
        self.assertEqual(stamp, {
            "version": 2,
            "revision": recovery.revision(2, host.snap.value),
        })
        self.assertEqual(stamp["revision"], recovery.revision(saved.version, saved.value))

        self.assertIsNone(await recovery.mutate(ops, ui.STATE, lambda snap: None))
        self.assertEqual(recovery.view_stamp(ops, ui.STATE), stamp)

        host.write = lambda host, ref, value, expected_version: NS(is_set=False)
        with self.assertRaises(recovery.StateConflict):
            await recovery.mutate(
                ops, ui.STATE, lambda snap: dict(copy.deepcopy(snap.value), page="papers"))
        self.assertEqual(recovery.view_stamp(ops, ui.STATE), stamp)

    async def test_handle_conflict_exhaustion_shows_retryable_notice(self):
        state = ui.unpack(NS(exists=False))
        state.update(page="tree", mode="tree")
        host, ops = self.host(state, version=1)
        host.write = self.conflict_then_ok(3)
        receipt = NS(accepted=True)
        plugin = ui.Research()
        event = NS(event_input=NS(
            target=NS(slot_id=ui.PANEL, instance_key="notebook"),
            payload={"action_id": "page_evolve"}))
        result = await plugin.handle(event, ops, AsyncMock(return_value=receipt))
        self.assertIs(result, receipt)
        self.assertEqual(host.sets, 4)
        self.assertEqual(host.snap.version, 2)
        self.assertEqual(host.snap.value["page"], "tree")
        self.assertEqual(host.snap.value["chat_note"], recovery.CONFLICT_NOTICE)
        ops.ui.render.assert_awaited()

    async def test_pick_off_conflict_exhaustion_keeps_retryable_notice(self):
        state = ui.unpack(NS(exists=False))
        state.update(page="tree", mode="tree", chat_note="旧提示", chat_target="x",
                     pending={"id": 1})
        host, ops = self.host(state, version=1)
        host.write = self.conflict_then_ok(3)
        receipt = NS(accepted=True)
        plugin = ui.Research()
        event = NS(event_input=NS(
            target=NS(slot_id=ui.BAR, instance_key="mode"), payload={"action_id": "pick_off"}))
        result = await plugin.handle(event, ops, AsyncMock(return_value=receipt))
        self.assertIs(result, receipt)
        self.assertEqual(host.sets, 4)
        self.assertEqual(host.snap.version, 2)
        self.assertEqual(host.snap.value["chat_note"], "退出未保存，请重试。")
        self.assertEqual(host.snap.value["pending"], {"id": 1})
        self.assertEqual(host.snap.value["chat_target"], "x")
        self.assertEqual(host.snap.value["page"], "tree")

    async def test_validate_dataset_conflict_exhaustion_reports_changed_state(self):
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
        calls = []

        async def get(ref):
            return NS(exists=True, version=1, value=copy.deepcopy(saved))

        async def put(ref, value, *, expected_version):
            calls.append((expected_version, "schemaVersion" in value))
            return NS(is_set=False)

        ops = NS(state=NS(get=get, set=put))
        reply = await plugin.validate_dataset(ops, state, NS(version=1))
        self.assertEqual(reply, "实验状态已变化，请查看当前进度。")
        self.assertEqual(calls, [(1, True)])

    async def test_continuity_application_conflict_returns_refresh_message(self):
        from package.plugins.research import continuity as c, lab

        state = dict(mode="report", active=0, branches=[dict(name="研究温度", notes=[])])
        lab.save(state, "t1", "夏季需要分区观测。")
        ctx = NS(session_id="a", metadata={"user_id": "u"})

        async def get(ref):
            return StateSnapshot(False, None, 0)

        async def set(ref, value, *, expected_version):
            return NS(is_set=False)

        ops = NS(session_context=ctx, state=NS(get=get, set=set))
        with patch.object(c, "host", AsyncMock(return_value=("ref", True, False))):
            reply = await c.perform(ops, state, "save")
        self.assertEqual(reply, "进度已变化，请刷新后重试。")

    async def test_start_conflict_exhaustion_returns_output_with_notice(self):
        state = ui.unpack(NS(exists=False))
        state.update(page="tree", mode="tree", branches=[{"name": "Q", "notes": []}],
                     tree_submission={"pending": True})
        host, ops = self.host(state, version=1)
        host.write = self.conflict_then_ok(3)
        plugin = ui.Research()
        event = NS(event_input=NS(turn_id="t", text="你好"))
        output = await plugin.start(event, ops, AsyncMock(return_value="host-output"))
        self.assertEqual(output, "host-output")
        self.assertEqual(host.sets, 4)
        self.assertEqual(host.snap.value["chat_note"], recovery.CONFLICT_NOTICE)
        self.assertIn("tree_submission", host.snap.value)
        self.assertEqual(host.snap.value["page"], "tree")

    async def test_step_conflict_exhaustion_returns_retryable_answer(self):
        from package.plugins.research import experiment

        state = ui.unpack(NS(exists=False))
        state.update(page="evolve", mode="evolve", active=0, branches=[{"name": "Q", "notes": []}])
        d = experiment.create(state, "study")
        d.update(status="running", step=4, auto=True, launch=True, request="old",
                 launchTurn="tok")
        host, ops = self.host(state, version=1)
        host.write = self.conflict_then_ok(3)
        plugin = ui.Research()
        plugin.inflight[plugin.sid(ops)] = dict(
            turn="t", local_reply="等待", design=d["id"], launchTurn="tok", launch_turn="tok")
        event = NS(event_input=NS(turn_id="t", index=0))
        out = await plugin.step(event, ops, AsyncMock(side_effect=AssertionError("called")))
        self.assertEqual(out.turn_id, "t")
        self.assertEqual(out.answer, recovery.CONFLICT_NOTICE)
        self.assertEqual(host.sets, 4)
        self.assertEqual(host.snap.value["chat_note"], recovery.CONFLICT_NOTICE)
        self.assertEqual(host.snap.value["design"].get("request"), "old")

    async def test_complete_conflict_exhaustion_returns_result_with_notice(self):
        from package.plugins.research import experiment

        state = ui.unpack(NS(exists=False))
        state.update(page="evolve", mode="evolve", active=0, branches=[{"name": "Q", "notes": []}])
        d = experiment.create(state, "study")
        host, ops = self.host(state, version=1)
        host.write = self.conflict_then_ok(3)
        plugin = ui.Research()
        plugin.inflight[plugin.sid(ops)] = dict(
            turn="t", design=d["id"], request_id="req", request="req",
            mode="evolve", ix=0, trace=[], passive=False)
        event = NS(event_input=NS(turn_id="t", reason="completed", answer="已完成。"))
        result = await plugin.complete(event, ops, AsyncMock(return_value="host-result"))
        self.assertEqual(result, "host-result")
        self.assertEqual(host.sets, 4)
        self.assertEqual(host.snap.value["chat_note"], recovery.CONFLICT_NOTICE)
        self.assertIsNone(host.snap.value["design"].get("request"))
        self.assertEqual(host.snap.value["page"], "evolve")


class ReaderViews(unittest.IsolatedAsyncioTestCase):
    def full(self):
        return dict(
            schemaVersion=1, mode="tree", active=0, page="tree", reader="@memory",
            branches=[{"name": "Q", "notes": ["SECRET-NOTE"]}], versions=[],
            design={"id": "d", "kind": "text", "status": "design", "step": 0},
            width=2, depth=5, budget=20, template="通用科学假设", direction="maximize",
            pending={"grant": True}, chat_note="UI only", outputs={"x": 1},
            preview_link={"path": "p", "key": "k"}, export_token="tok", mcp="mcp_x",
            experiments={}, sd_history={}, seq=1,
        )

    def test_view_limits_fields_and_rejects_unknown_readers(self):
        state = self.full()
        self.assertEqual(set(recovery.READER_FIELDS), {"prompt", "tool", "report", "ui"})
        prompt = recovery.view(state, "prompt")
        self.assertTrue(set(prompt) <= set(recovery.READER_FIELDS["prompt"]))
        for key in ("mode", "active", "branches", "versions", "design", "width",
                    "depth", "budget", "template", "direction"):
            self.assertIn(key, prompt)
        for key in ("page", "reader", "pending", "chat_note", "outputs", "preview_link",
                    "export_token", "mcp"):
            self.assertNotIn(key, prompt)
        report = recovery.view(state, "report")
        self.assertEqual(set(report), {"active", "branches", "versions"})
        tool = recovery.view(state, "tool")
        self.assertTrue(set(tool) <= set(recovery.READER_FIELDS["tool"]))
        self.assertIn("branches", tool)
        self.assertIn("mcp", tool)
        for key in ("pending", "preview_link", "chat_note", "outputs", "reader"):
            self.assertNotIn(key, tool)
        ui = recovery.view(state, "ui")
        for key in ("page", "reader", "chat_note", "pending", "outputs", "preview_link"):
            self.assertIn(key, ui)
        for reader in ("", "unknown", None):
            self.assertEqual(recovery.view(state, reader), {})
        self.assertEqual(recovery.view(None, "prompt"), {})
        self.assertEqual(recovery.view({}, "prompt"), {})
        prompt["mode"] = "off"
        self.assertEqual(state["mode"], "tree")

    def test_prompt_paths_use_the_prompt_view(self):
        from dataclasses import dataclass
        from package.plugins.research import prompt_sd

        @dataclass(frozen=True)
        class Result:
            sections: tuple

        state = self.full()
        state["versions"] = [
            dict(id=4, branch=0, calculation=dict(stdout="平均值 = 5\nUNTRUSTED text 3"))]
        state["pending"] = {"grant": "PENDING-ONLY"}
        with patch.object(recovery, "view", wraps=recovery.view) as view:
            lead = prompt_sd.tree_instructions(state)
            record = prompt_sd.numeric_record(state)
            text = prompt_sd.compose(Result(()), [], "tree", "question", state).sections[0].text
        self.assertIn("平均值 = 5", record)
        self.assertNotIn("UNTRUSTED", record)
        self.assertIn("maxNodes", lead)
        self.assertNotIn("SECRET-NOTE", text)
        self.assertNotIn("PENDING-ONLY", text)
        self.assertIn("prompt", [call.args[1] for call in view.call_args_list])

    def test_report_capture_reads_only_the_report_view(self):
        from package.plugins.research import lab, report_refs

        state = dict(
            mode="report", active=0, versions=[], pending={"grant": "PENDING-ONLY"},
            branches=[dict(name="主问题", notes=["record", "42 · A paper"],
                           citations={"42 · A paper": dict(identifier="42", title="A paper")})])
        lab.save(state, "initial", "data")
        with patch.object(recovery, "view", wraps=recovery.view) as view:
            frozen = report_refs.capture(state)
        self.assertEqual([call.args[1] for call in view.call_args_list], ["report"])
        self.assertEqual(frozen["sources"], ["record", "42 · A paper"])
        self.assertEqual(len(frozen["citations"]), 1)
        self.assertEqual((len(frozen["inputs"]), frozen["reference_schema"]), (1, 1))
        with patch.object(recovery, "view", return_value={}):
            with self.assertRaises(KeyError):
                report_refs.capture(state)

    async def test_extension_prompt_reads_state_through_the_prompt_view(self):
        from dataclasses import dataclass
        from package.plugins.research import prompt_sd

        @dataclass(frozen=True)
        class Result:
            sections: tuple

        state = self.full()
        plugin = ui.Research()
        ops = NS(session_context=NS(session_id="view-turn", metadata={"user_id": "id"}))
        plugin.inflight[plugin.sid(ops)] = dict(
            mode="tree", state=state, ix=0, turn="t", facts="FACTS", control="")
        event = NS(event_input=NS(tools=()))
        with patch.object(recovery, "view", wraps=recovery.view) as view:
            rendered = await plugin.prompt(event, ops, AsyncMock(return_value=Result(())))
        body = rendered.sections[0].text
        self.assertIn("SD_RESEARCH", body)
        self.assertIn("prompt", [call.args[1] for call in view.call_args_list])
        self.assertNotIn("SECRET-NOTE", body)


class StateReads(unittest.IsolatedAsyncioTestCase):
    def state(self):
        return dict(
            schemaVersion=1, mode="tree", active=0, page="tree", reader="@memory",
            branches=[{"name": "Q", "notes": ["SECRET-NOTE"]}], versions=[],
            design={"id": "d1", "kind": "text", "status": "design", "step": 0},
            pending={"grant": True}, mcp="mcp_x",
        )

    async def test_snapshot_or_get_prefers_the_versioned_turn_snapshot(self):
        state = self.state()
        turn = dict(state=state, state_version=7)
        ops = NS(session_context=NS(session_id="state-reads", metadata={}),
                 state=NS(get=AsyncMock(side_effect=AssertionError("live read")),
                          set=AsyncMock()))
        snap = await recovery.snapshot_or_get(ops, turn, ui.STATE)
        self.assertEqual((snap.exists, snap.version), (True, 7))
        self.assertEqual(snap.value, state)
        snap.value["mode"] = "off"
        snap.value["branches"][0]["notes"].append("changed")
        self.assertEqual(turn["state"]["mode"], "tree")
        self.assertEqual(turn["state"]["branches"][0]["notes"], ["SECRET-NOTE"])

        prompt = await recovery.snapshot_or_get(ops, turn, ui.STATE, reader="prompt")
        self.assertNotIn("pending", prompt.value)
        self.assertNotIn("reader", prompt.value)
        tool = await recovery.snapshot_or_get(ops, turn, ui.STATE, reader="tool")
        self.assertIn("mcp", tool.value)
        self.assertNotIn("pending", tool.value)
        ops.state.get.assert_not_awaited()

    async def test_snapshot_or_get_falls_back_to_get_without_a_versioned_snapshot(self):
        live = StateSnapshot(True, {"mode": "tree", "pending": {"x": 1}}, 4)
        ops = NS(session_context=NS(session_id="state-reads", metadata={}),
                 state=NS(get=AsyncMock(return_value=live), set=AsyncMock()))
        state = self.state()
        absent = (None, {}, dict(state=state), dict(state_version=7),
                  dict(state=state, state_version="7"))
        for turn in absent:
            snap = await recovery.snapshot_or_get(ops, turn, ui.STATE)
            self.assertEqual((snap.exists, snap.version), (True, 4))
            self.assertEqual(snap.value, {"mode": "tree", "pending": {"x": 1}})
        snap = await recovery.snapshot_or_get(ops, state, ui.STATE)
        self.assertEqual(snap.version, 4)
        ref = ui.graph_setting(ops)
        snap = await recovery.snapshot_or_get(ops, dict(state=state, state_version=7), ref)
        self.assertEqual(snap.version, 4)
        self.assertEqual(ops.state.get.await_count, len(absent) + 2)
        with patch.object(recovery, "view", wraps=recovery.view) as view:
            snap = await recovery.snapshot_or_get(
                ops, dict(state=state, state_version="7"), ui.STATE, reader="tool")
        self.assertNotIn("pending", snap.value)
        self.assertEqual([call.args[1] for call in view.call_args_list], ["tool"])

    async def test_source_claims_read_state_through_snapshot_or_get(self):
        from package.plugins.research import source_claims

        state = self.state()
        turn = dict(user_query="查图谱", request_id="req", state=state, state_version=7)
        host = NS(sid=lambda ops: ("id", "state-reads"),
                  inflight={("id", "state-reads"): turn})
        calls = []

        async def get(ref):
            calls.append(ref)
            if getattr(ref, "scope", "") == "application":
                return StateSnapshot(False, None, 0)
            raise AssertionError("session state must come from the turn snapshot")

        ops = NS(session_context=NS(session_id="state-reads", metadata={"user_id": "id"}),
                 state=NS(get=get, set=AsyncMock()))
        with patch.object(source_claims, "uploads", AsyncMock(return_value={})), \
                patch.object(recovery, "snapshot_or_get", wraps=recovery.snapshot_or_get) as read:
            result = await source_claims.invoke(host, ops, turn, "query_graph", {"query": ""})
        self.assertEqual(result, {"error": "invalid_query"})
        read.assert_awaited_once()
        self.assertEqual(read.await_args.args[1:], (turn, ui.STATE))
        self.assertEqual(len(calls), 1)

    async def test_agent_tools_read_state_through_snapshot_or_get(self):
        from package.plugins.research import agent_tools

        state = self.state()
        turn = dict(user_query="停止实验", request_id="req", state=state, state_version=5)
        host = ui.Research()
        ops = NS(session_context=NS(session_id="state-reads", metadata={"user_id": "id"}))
        host.inflight[host.sid(ops)] = turn
        # Session state must come from the turn snapshot, never a live read. The
        # account-level defaults that attach_defaults reads are a different ref.
        async def get(ref):
            if getattr(ref, "scope", "") == "application":
                return StateSnapshot(False, None, 0)
            raise AssertionError("live read")
        ops.state = NS(get=AsyncMock(side_effect=get), set=AsyncMock())
        with patch.object(recovery, "snapshot_or_get", wraps=recovery.snapshot_or_get) as read:
            result = await agent_tools.invoke(host, ops, "stop_evolve_run", {"runId": "other"})
        self.assertEqual(result, {"status": "not_found"})
        read.assert_awaited_once()
        self.assertEqual(read.await_args.args[1:], (turn, ui.STATE))


class TurnSnapshots(unittest.IsolatedAsyncioTestCase):
    """K4: one versioned state snapshot and graph preference per turn."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = patch.object(recovery.setup_sd, "STATE_DIR", Path(self.tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    def host(self, state, version=1, disabled=False):
        class Host:
            def __init__(self, snap, pref):
                self.snap = snap
                self.pref = pref
                self.reads = []
                self.set_refs = []

            async def get(self, ref):
                scope = getattr(ref, "scope", "")
                self.reads.append(scope)
                target = self.pref if scope == "application" else self.snap
                return StateSnapshot(
                    target.exists, copy.deepcopy(target.value), target.version)

            async def set(self, ref, value, *, expected_version):
                scope = getattr(ref, "scope", "")
                self.set_refs.append(scope)
                target = self.pref if scope == "application" else self.snap
                if expected_version != target.version:
                    return NS(is_set=False)
                updated = StateSnapshot(True, copy.deepcopy(value), target.version + 1)
                if scope == "application":
                    self.pref = updated
                else:
                    self.snap = updated
                return NS(is_set=True, version=updated.version)

        host = Host(
            StateSnapshot(True, copy.deepcopy(state), version),
            StateSnapshot(True, {"disabled": disabled}, 3),
        )
        ops = NS(session_context=NS(session_id="turn-snap", metadata={"user_id": "id"}),
                 state=NS(get=host.get, set=host.set),
                 ui=NS(render=AsyncMock()),
                 tool=NS(register=AsyncMock()),
                 session=NS(model=AsyncMock(return_value="m")))
        return host, ops

    @staticmethod
    def event(content, turn="t1"):
        import json
        msg = {"type": "user input", "origin_kind": "external_user_authored",
               "source": "webui", "content": content}
        return NS(event_input=NS(turn_id=turn, text="你收到一条消息：\n" + json.dumps(msg)))

    async def test_start_records_the_turn_snapshot_version_and_graph_preference(self):
        for disabled, version in ((True, 2), (False, 5)):
            state = ui.unpack(NS(exists=False))
            state.update(mode="tree", page="tree", branches=[{"name": "Q", "notes": []}])
            host, ops = self.host(state, version=version, disabled=disabled)
            plugin = ui.Research()
            with patch.object(recovery, "capture", wraps=recovery.capture) as capture:
                await plugin.start(self.event("你好"), ops, AsyncMock(return_value="out"))
            self.assertEqual([call.args[1] for call in capture.await_args_list],
                             [ui.graph_setting(ops), ui.STATE])
            # attach_defaults reads the account-level defaults once per turn entry,
            # after the session state and before the graph preference capture.
            self.assertEqual(host.reads, ["session", "application", "application", "session"])
            turn = plugin.inflight[plugin.sid(ops)]
            self.assertIn("brief", turn)
            self.assertEqual(turn["state_version"], version)
            self.assertIs(turn["graph_disabled"], disabled)
            snap = await recovery.snapshot_or_get(ops, turn, ui.STATE)
            self.assertEqual(snap.version, version)
            self.assertEqual(snap.value["mode"], "tree")

    async def test_start_updates_the_declared_version_after_it_commits(self):
        state = ui.unpack(NS(exists=False))
        state.update(mode="tree", page="tree", branches=[{"name": "主问题", "notes": []}])
        host, ops = self.host(state, version=1, disabled=True)
        plugin = ui.Research()
        await plugin.start(self.event("17 加 25"), ops, AsyncMock(return_value="out"))
        turn = plugin.inflight[plugin.sid(ops)]
        self.assertIn("session", host.set_refs)
        self.assertEqual(host.snap.version, 2)
        self.assertEqual(turn["state_version"], host.snap.version)
        self.assertIs(turn["graph_disabled"], True)

    async def test_ready_reads_the_turn_snapshot_without_rereading_state(self):
        state = ui.unpack(NS(exists=False))
        state.update(mode="tree", page="tree", branches=[{"name": "Q", "notes": []}],
                     last_reply="req-1")
        host, ops = self.host(state, version=4)
        plugin = ui.Research()
        plugin.inflight[plugin.sid(ops)] = dict(state=state, state_version=4)
        ops.state = NS(get=AsyncMock(side_effect=AssertionError("live read")), set=host.set)
        event = NS(event_input=NS(target=NS(
            slot_id=ui.AFTER, instance_key="req-1", session_id="turn-snap", package_id="")))
        done = AsyncMock(return_value="rendered")
        self.assertEqual(await plugin.ready(event, ops, done), "rendered")
        ops.ui.render.assert_awaited_once()
        done.assert_awaited_once()

    async def test_ready_without_a_versioned_turn_falls_back_to_live_state(self):
        state = ui.unpack(NS(exists=False))
        state.update(mode="tree", page="tree", branches=[{"name": "Q", "notes": []}],
                     last_reply="req-2")
        host, ops = self.host(state, version=3)
        plugin = ui.Research()
        plugin.inflight[plugin.sid(ops)] = dict(state=state)
        event = NS(event_input=NS(target=NS(
            slot_id=ui.AFTER, instance_key="req-2", session_id="turn-snap", package_id="")))
        self.assertEqual(await plugin.ready(event, ops, AsyncMock(return_value="rendered")),
                         "rendered")
        ops.ui.render.assert_awaited_once()
        self.assertEqual(host.reads, ["session"])


class TraceCheckpoints(unittest.IsolatedAsyncioTestCase):
    """K5: version-and-digest trace checkpoints at start, commit and complete."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = patch.object(recovery.setup_sd, "STATE_DIR", Path(self.tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    def host(self, state, version=1):
        class Host:
            def __init__(self, snap):
                self.snap = snap
                self.fail = False

            async def get(self, ref):
                return StateSnapshot(
                    self.snap.exists, copy.deepcopy(self.snap.value), self.snap.version)

            async def set(self, ref, value, *, expected_version):
                if self.fail or expected_version != self.snap.version:
                    return NS(is_set=False)
                self.snap = StateSnapshot(True, copy.deepcopy(value), self.snap.version + 1)
                return NS(is_set=True, version=self.snap.version)

        host = Host(StateSnapshot(True, copy.deepcopy(state), version))
        ops = NS(session_context=NS(session_id="trace", metadata={"user_id": "id"}),
                 state=NS(get=host.get, set=host.set),
                 ui=NS(render=AsyncMock()),
                 tool=NS(register=AsyncMock()),
                 session=NS(model=AsyncMock(return_value="m")))
        return host, ops

    @staticmethod
    def state():
        s = ui.unpack(NS(exists=False))
        s.update(mode="tree", page="tree", branches=[{"name": "Q", "notes": []}])
        return s

    async def test_checkpoint_records_fresh_version_and_digest(self):
        import hashlib

        host, ops = self.host(self.state(), version=2)
        first = await recovery.checkpoint(ops, "start", ui.STATE)
        digest = hashlib.sha256(
            recovery.canonical_json(host.snap.value).encode()).hexdigest()
        self.assertEqual(set(first), {"phase", "ref", "version", "digest"})
        self.assertEqual(first["phase"], "start")
        self.assertEqual(first["ref"], "science.discovery.research:session:research")
        self.assertEqual(first["version"], 2)
        self.assertEqual(first["digest"], digest)
        self.assertEqual(recovery.revision(2, host.snap.value), "2:" + digest)
        self.assertEqual(recovery.checkpoints(ops, ui.STATE), [first])

        await recovery.mutate(ops, ui.STATE, lambda snap: dict(snap.value, page="evolve"))
        second = await recovery.checkpoint(ops, "complete", ui.STATE)
        self.assertEqual(second["version"], 3)
        self.assertNotEqual(second["digest"], first["digest"])
        self.assertEqual([row["phase"] for row in recovery.checkpoints(ops, ui.STATE)],
                         ["start", "complete"])

        host.fail = True
        with self.assertRaises(recovery.StateConflict):
            await recovery.mutate(ops, ui.STATE, lambda snap: dict(snap.value, page="papers"))
        third = await recovery.checkpoint(ops, "commit", ui.STATE)
        self.assertEqual(third["version"], 3)
        self.assertEqual(third["digest"], second["digest"])
        self.assertEqual(len(recovery.checkpoints(ops, ui.STATE)), 3)
        self.assertEqual(recovery.checkpoints(ops, ui.graph_setting(ops)), [])

    async def test_checkpoint_history_keeps_the_newest_64(self):
        host, ops = self.host(self.state(), version=1)
        rows = []
        for i in range(70):
            await recovery.mutate(
                ops, ui.STATE, lambda snap, i=i: dict(snap.value, page=f"p{i}"))
            rows.append(await recovery.checkpoint(ops, "commit", ui.STATE))
        history = recovery.checkpoints(ops, ui.STATE)
        self.assertEqual(len(history), recovery.CHECKPOINT_LIMIT)
        self.assertEqual(recovery.CHECKPOINT_LIMIT, 64)
        self.assertEqual(history[0]["version"], host.snap.version - 63)
        self.assertEqual(history[-1]["version"], host.snap.version)
        self.assertEqual([row["version"] for row in history],
                         [row["version"] for row in rows[-64:]])
        self.assertEqual(history[0]["digest"], rows[-64]["digest"])

    @staticmethod
    def event(content, turn="t1"):
        import json
        msg = {"type": "user input", "origin_kind": "external_user_authored",
               "source": "webui", "content": content}
        return NS(event_input=NS(turn_id=turn, text="你收到一条消息：\n" + json.dumps(msg)))

    async def test_start_records_a_start_checkpoint(self):
        import hashlib

        host, ops = self.host(self.state(), version=1)
        plugin = ui.Research()
        await plugin.start(self.event("你好"), ops, AsyncMock(return_value="out"))
        rows = recovery.checkpoints(ops, ui.STATE)
        self.assertEqual([row["phase"] for row in rows], ["start"])
        self.assertEqual(rows[0]["version"], 1)
        self.assertEqual(rows[0]["digest"], hashlib.sha256(
            recovery.canonical_json(host.snap.value).encode()).hexdigest())

    async def test_handle_commit_records_a_commit_checkpoint(self):
        import hashlib

        host, ops = self.host(self.state(), version=1)
        plugin = ui.Research()
        event = NS(event_input=NS(
            target=NS(slot_id=ui.PANEL, instance_key="notebook"),
            payload={"action_id": "page_evolve"}))
        receipt = NS(accepted=True)
        result = await plugin.handle(event, ops, AsyncMock(return_value=receipt))
        self.assertIs(result, receipt)
        self.assertEqual(host.snap.version, 2)
        rows = recovery.checkpoints(ops, ui.STATE)
        self.assertEqual([row["phase"] for row in rows], ["commit"])
        self.assertEqual(rows[0]["version"], 2)
        self.assertEqual(rows[0]["digest"], hashlib.sha256(
            recovery.canonical_json(host.snap.value).encode()).hexdigest())

    async def test_complete_finalize_records_a_complete_checkpoint(self):
        import hashlib

        host, ops = self.host(self.state(), version=1)
        plugin = ui.Research()
        plugin.inflight[plugin.sid(ops)] = dict(
            turn="t", request_id="req", request="req", mode="tree", ix=0,
            trace=[], passive=False, sources=[], mcp=None, query_sha=None)
        event = NS(event_input=NS(turn_id="t", reason="completed", answer="已保存。"))
        result = await plugin.complete(event, ops, AsyncMock(return_value="host-result"))
        self.assertEqual(result, "host-result")
        self.assertEqual(host.snap.version, 2)
        rows = recovery.checkpoints(ops, ui.STATE)
        self.assertEqual([row["phase"] for row in rows], ["complete"])
        self.assertEqual(rows[0]["version"], 2)
        self.assertEqual(rows[0]["digest"], hashlib.sha256(
            recovery.canonical_json(host.snap.value).encode()).hexdigest())


class HistoryHydrate(unittest.IsolatedAsyncioTestCase):
    """J5: rebuild whitelisted state from paired host tool history."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = patch.object(recovery.setup_sd, "STATE_DIR", Path(self.tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    def ops(self, host, messages=None, *, session=True, error=None):
        class Hook:
            def __init__(self):
                self.calls = 0

            async def messages(self):
                self.calls += 1
                if error is not None:
                    raise error
                return copy.deepcopy(messages if messages is not None else [])

        hook = Hook()
        ops = NS(session_context=NS(session_id="hydrate", metadata={"user_id": "id"}),
                 state=NS(get=host.get, set=host.set),
                 ui=NS(render=AsyncMock()), tool=NS(register=AsyncMock()))
        if session:
            ops.session = NS(messages=hook.messages)
        return ops, hook

    def host(self, exists=False, value=None, version=0):
        class Host:
            def __init__(self):
                self.snap = StateSnapshot(exists, copy.deepcopy(value), version)
                self.sets = 0
                self.conflict = False

            async def get(self, ref):
                return StateSnapshot(
                    self.snap.exists, copy.deepcopy(self.snap.value), self.snap.version)

            async def set(self, ref, value, *, expected_version):
                self.sets += 1
                if self.conflict or expected_version != self.snap.version:
                    return NS(is_set=False)
                self.snap = StateSnapshot(True, copy.deepcopy(value), self.snap.version + 1)
                return NS(is_set=True, version=self.snap.version)

        return Host()

    @staticmethod
    def call(cid, tool, args, **extra):
        return {"tool_use_id": cid, "tool": tool, "input": args, **extra}

    @staticmethod
    def assistant(*uses):
        return {"role": "assistant", "text": "", "toolUses": list(uses)}

    @staticmethod
    def results(*rows):
        return {"role": "user", "text": "", "toolUses": [], "toolResults": list(rows)}

    @staticmethod
    def result(cid, payload):
        return {"tool_use_id": cid, "text": "", "isError": False, "result": payload}

    async def test_host_state_and_private_copy_stay_ahead_of_history(self):
        state = ui.unpack(NS(exists=False))
        state.update(mode="tree", branches=[{"name": "Q", "notes": ["n"]}])
        host = self.host(True, state, 4)
        ops, hook = self.ops(host)
        snap = await recovery.get(ops, ui.STATE)
        self.assertEqual((snap.exists, snap.version), (True, 4))
        self.assertEqual(snap.value["branches"][0]["notes"], ["n"])
        self.assertEqual((hook.calls, host.sets), (0, 0))

        saved = ui.unpack(NS(exists=False))
        saved.update(mode="tree", design={"id": "d", "status": "design", "step": 1})
        host = self.host()
        ops, hook = self.ops(host,[self.assistant(self.call("c1", "search_literature", {
            "query": "q", "source": "all", "limit": 5}))])
        recovery.write(recovery.location(ops, ui.STATE), saved)
        snap = await recovery.get(ops, ui.STATE)
        self.assertEqual((snap.exists, snap.version), (True, 0))
        self.assertTrue(snap.value["design"]["restoredDesign"])
        self.assertEqual(snap.value["design"]["status"], "design")
        self.assertEqual((hook.calls, host.sets), (0, 0))

    async def test_history_pairs_calls_and_rebuilds_notes_and_versions(self):
        import json
        from package.plugins.research import lab

        rows = [{"identifier": "10.1/a", "title": "A paper", "abstract": "long", "source": "crossref"},
                {"identifier": "10.1/b", "title": "B paper", "abstract": "x"}]
        sha = "a" * 64
        messages = [
            {"role": "user", "text": "查文献", "toolUses": []},
            self.assistant(self.call("call-1", "search_literature",
                                     {"query": "crispr", "source": "all", "limit": 5})),
            self.results({"tool_use_id": "call-1", "isError": False, "text": json.dumps(
                {"query": "crispr", "source": "all", "rows": rows, "saved": True})}),
            self.assistant(self.call("call-2", "declare_artifact", {"path": "report.md"})),
            self.results(self.result("call-2", {
                "artifact_id": "result-1", "version_id": "version-1", "path": "report.md",
                "sha256": sha, "unchanged": False})),
            self.results(self.result("call-9", {"query": "q", "source": "s", "rows": rows})),
            self.assistant(self.call("call-3", "search_literature", {
                "query": "q3", "source": "all", "limit": 5})),
            self.results({"tool_use_id": "call-3", "text": "", "isError": True, "result": {
                "query": "q3", "source": "all", "rows": [{"identifier": "bad", "title": "bad"}]}}),
            self.assistant(self.call("call-4", "search_literature", {
                "query": "q4", "source": "all", "limit": 5})),
            self.results(self.result("call-4", {"error": "文献服务失败"})),
        ]
        host = self.host()
        ops, hook = self.ops(host, messages)
        snap = await recovery.get(ops, ui.STATE)
        self.assertTrue(snap.exists)
        value = snap.value
        self.assertIs(value["rebuilt_from_history"], True)
        self.assertLessEqual(set(value) - {"rebuilt_from_history"}, set(recovery.FIELDS))
        self.assertEqual(value["mode"], "off")
        self.assertEqual(value["schemaVersion"], recovery.SCHEMA_VERSION)
        branch = value["branches"][0]
        self.assertEqual(branch["notes"], ["10.1/a · A paper", "10.1/b · B paper"])
        self.assertEqual(branch["citations"]["10.1/a · A paper"],
                         {"identifier": "10.1/a", "title": "A paper", "source": "crossref"})
        self.assertIn(lab.digest("10.1/a · A paper"), branch["note_ids"])
        self.assertEqual(branch["papers"], {"query": "crispr", "source": "all", "rows": rows})
        self.assertEqual(len(value["versions"]), 1)
        record = value["versions"][0]
        self.assertEqual(record["id"], 1)
        self.assertEqual(record["branch"], 0)
        self.assertEqual(record["path"], ["主问题"])
        self.assertEqual(record["stage"], "report")
        self.assertEqual(record["turn"], "call-2")
        self.assertEqual(record["file"], "report.md")
        self.assertEqual(record["sha"], sha)
        self.assertEqual(record["origin"], "llm_declared")
        self.assertEqual(record["artifact_root"], 1)
        self.assertEqual((record["text"], record["cut"], record["previous"]), ("", True, None))
        self.assertEqual(value["seq"], 1)
        unpacked = ui.unpack(snap)
        self.assertEqual(unpacked["branches"][0]["notes"], branch["notes"])
        self.assertIs(unpacked["rebuilt_from_history"], True)
        self.assertEqual((host.sets, hook.calls), (1, 1))
        self.assertEqual(host.snap.value, value)
        self.assertEqual(snap.version, 1)
        saved = recovery.read(recovery.location(ops, ui.STATE))
        self.assertIn("branches", saved)
        self.assertNotIn("rebuilt_from_history", saved)

    async def test_paired_result_on_the_call_and_json_text_are_read(self):
        import json

        first = {"query": "first", "source": "all",
                 "rows": [{"identifier": "id1", "title": "T1"}]}
        second = {"query": "second", "source": "host",
                  "rows": [{"identifier": "id2", "title": "T2"}], "provider": "mcp_web"}
        messages = [self.assistant(
            self.call("c1", "search_literature", {"query": "first"}, text=json.dumps(first)),
            self.call("c2", "search_literature", {"query": "bad"}, text="not json"),
            self.call("c3", "search_literature", {"query": "failed"}, isError=True,
                      result=first),
            self.call("c4", "search_literature", {"query": "second"}, result=second),
        )]
        host = self.host()
        ops, hook = self.ops(host, messages)
        snap = await recovery.get(ops, ui.STATE)
        branch = snap.value["branches"][0]
        self.assertEqual(branch["notes"], ["id1 · T1", "id2 · T2"])
        self.assertEqual(branch["papers"], {
            "query": "second", "source": "host", "provider": "mcp_web",
            "rows": second["rows"]})
        self.assertEqual((host.sets, hook.calls, snap.version), (1, 1, 1))

    async def test_unmatched_or_failed_history_returns_the_original_snapshot(self):
        messages = [
            {"role": "user", "text": "你好", "toolUses": []},
            {"role": "assistant", "text": "你好", "toolUses": []},
            self.assistant(self.call("c1", "query_graph", {"query": "x"})),
            self.results(self.result("c1", {"hits": [], "total": 0, "truncated": False})),
            self.results(self.result("c2", {"query": "q", "source": "s", "rows": []})),
            self.assistant(self.call("c3", "search_literature", {"query": "q"})),
            self.results(self.result("c3", {"query": "q", "source": "s", "rows": "bad"})),
            self.assistant(self.call("c4", "declare_artifact", {"path": "a.md"})),
            self.results(self.result("c4", {"artifact_id": "result-1", "version_id": "version-1",
                                            "path": "a.md", "sha256": "a" * 64,
                                            "unchanged": True})),
        ]
        host = self.host()
        ops, hook = self.ops(host, messages)
        snap = await recovery.get(ops, ui.STATE)
        self.assertEqual((snap.exists, snap.value, snap.version), (False, None, 0))
        self.assertEqual((host.sets, hook.calls), (0, 1))
        self.assertFalse(recovery.location(ops, ui.STATE).exists())

    async def test_unavailable_history_keeps_the_original_snapshot(self):
        host = self.host()
        ops, _ = self.ops(host, session=False)
        snap = await recovery.get(ops, ui.STATE)
        self.assertEqual((snap.exists, snap.version, host.sets), (False, 0, 0))

        host = self.host()
        ops, hook = self.ops(host, error=RuntimeError("session.messages requires SessionContext"))
        snap = await recovery.get(ops, ui.STATE)
        self.assertEqual((snap.exists, snap.version, host.sets, hook.calls), (False, 0, 0, 1))

        host = self.host()
        ops, hook = self.ops(host, {"messages": []})
        snap = await recovery.get(ops, ui.STATE)
        self.assertEqual((snap.exists, snap.version, host.sets), (False, 0, 0))

    async def test_conflicting_write_back_returns_the_rebuilt_value_without_raising(self):
        messages = [self.assistant(self.call("c1", "search_literature", {"query": "q"})),
                    self.results(self.result("c1", {
                        "query": "q", "source": "all",
                        "rows": [{"identifier": "id", "title": "T"}]}))]
        host = self.host()
        host.conflict = True
        ops, hook = self.ops(host, messages)
        snap = await recovery.get(ops, ui.STATE)
        self.assertTrue(snap.exists)
        self.assertEqual(snap.version, 0)
        self.assertIs(snap.value["rebuilt_from_history"], True)
        self.assertEqual(snap.value["branches"][0]["notes"], ["id · T"])
        self.assertEqual((host.sets, hook.calls), (1, 1))
        self.assertFalse(host.snap.exists)

    async def test_history_rebuild_keeps_the_newest_64_versions_in_order(self):
        import hashlib

        messages = []
        for i in range(1, 71):
            messages.append(self.assistant(self.call(f"c{i}", "declare_artifact", {"path": f"r{i}.md"})))
            sha = hashlib.sha256(str(i).encode()).hexdigest()
            messages.append(self.results(self.result(f"c{i}", {
                "artifact_id": f"result-{i}", "version_id": f"version-{i}",
                "path": f"r{i}.md", "sha256": sha, "unchanged": False})))
        host = self.host()
        ops, hook = self.ops(host, messages)
        snap = await recovery.get(ops, ui.STATE)
        versions = snap.value["versions"]
        self.assertEqual(len(versions), 64)
        self.assertEqual([v["id"] for v in versions], list(range(7, 71)))
        self.assertEqual(snap.value["seq"], 70)
        self.assertIsNone(versions[0]["previous"])
        for before, after in zip(versions, versions[1:]):
            self.assertEqual(after["previous"], before["sha"])
        self.assertEqual((host.sets, snap.version), (1, 1))

    async def test_notes_stop_at_twelve_and_duplicate_titles_are_kept_once(self):
        first = {"query": "one", "source": "all",
                 "rows": [{"identifier": f"id{i}", "title": f"T{i}"} for i in range(1, 9)]}
        second = {"query": "two", "source": "all", "rows": [
            {"identifier": "id8", "title": "T8"}] + [
            {"identifier": f"id{i}", "title": f"T{i}"} for i in range(9, 17)]}
        messages = [self.assistant(self.call("c1", "search_literature", {"query": "one"}),
                                   self.call("c2", "search_literature", {"query": "two"})),
                    self.results(self.result("c1", first), self.result("c2", second))]
        host = self.host()
        ops, _ = self.ops(host, messages)
        snap = await recovery.get(ops, ui.STATE)
        branch = snap.value["branches"][0]
        expected = [f"id{i} · T{i}" for i in range(1, 13)]
        self.assertEqual(len(branch["notes"]), 12)
        self.assertEqual(branch["notes"], expected)
        self.assertEqual(list(branch["citations"]), branch["notes"])
        self.assertEqual(branch["papers"]["query"], "two")

    async def test_application_scope_never_hydrates_from_history(self):
        messages = [self.assistant(self.call("c1", "search_literature", {"query": "q"})),
                    self.results(self.result("c1", {
                        "query": "q", "source": "all",
                        "rows": [{"identifier": "id", "title": "T"}]}))]
        host = self.host()
        ops, hook = self.ops(host, messages)
        snap = await recovery.get(ops, ui.graph_setting(ops))
        self.assertEqual((snap.exists, snap.version, host.sets, hook.calls), (False, 0, 0, 0))
