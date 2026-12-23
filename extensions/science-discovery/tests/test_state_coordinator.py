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
