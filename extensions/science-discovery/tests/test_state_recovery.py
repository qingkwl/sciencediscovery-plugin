"""End-to-end state recovery chain (PLG-STATE-01).

Covers session state -> private recovery file -> concurrent writes -> version
conflict -> restart recovery, plus the size and count limits.
"""
import asyncio
import copy
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from openjiuwen.core.extension.data.state_models import StateSnapshot
from package.plugins.research import continuity, lab, recovery, extension as ui


def key_of(ref):
    return (getattr(ref, "scope", ""), getattr(ref, "key", ""))


class Host:
    """In-memory host state store with the same CAS contract as data/state.py."""

    def __init__(self):
        self.snaps = {}
        self.sets = []
        self.write = None

    def snap(self, ref):
        return self.snaps.get(key_of(ref), StateSnapshot(False, None, 0))

    async def get(self, ref):
        snap = self.snap(ref)
        return StateSnapshot(snap.exists, copy.deepcopy(snap.value), snap.version)

    async def set(self, ref, value, *, expected_version):
        self.sets.append((key_of(ref), expected_version))
        if self.write is not None:
            return await self.write(self, ref, value, expected_version)
        snap = self.snap(ref)
        if expected_version != snap.version:
            return NS(is_set=False)
        updated = StateSnapshot(True, copy.deepcopy(value), snap.version + 1)
        self.snaps[key_of(ref)] = updated
        return NS(is_set=True, version=updated.version)


def make_ops(host, *, session_id="recover-1", user_id="u1"):
    return NS(
        session_context=NS(session_id=session_id, metadata={"user_id": user_id}),
        state=NS(get=host.get, set=host.set),
        ui=NS(render=AsyncMock()),
        tool=NS(register=AsyncMock()),
        session=NS(model=AsyncMock(return_value="m")),
    )


def research(mode="tree"):
    state = ui.unpack(NS(exists=False))
    state.update(mode=mode, page="tree", branches=[{"name": "主问题", "notes": []}])
    return state


class EndToEnd(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = patch.object(recovery.setup_sd, "STATE_DIR", Path(self.tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_session_state_recovery_file_whitelist_and_restart_roundtrip(self):
        host = Host()
        ops = make_ops(host)
        state = research()
        state["branches"][0]["notes"] = ["证据一"]
        state["versions"] = [{"id": 1, "branch": 0, "text": "正文", "sources": []}]
        state.update(page="versions", version=1, detail="read")
        saved = await recovery.mutate(ops, ui.STATE, lambda snap: dict(
            state, pending={"grant": True}, outputs={"f": ["a"]},
            export_token="secret", reader="/private", chat_note="提示"))
        self.assertEqual(saved.version, 1)
        self.assertEqual(host.snaps[key_of(ui.STATE)].version, 1)

        path = recovery.location(ops, ui.STATE)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.read_bytes().split(b"\n", 1)[0].decode(),
                         hashlib.sha256(path.read_bytes().split(b"\n", 1)[1]).hexdigest())
        copy = recovery.read(path)
        self.assertEqual(copy, recovery.clean(host.snaps[key_of(ui.STATE)].value))
        self.assertEqual(copy["branches"][0]["notes"], ["证据一"])
        self.assertEqual(copy["versions"], state["versions"])
        self.assertEqual((copy["mode"], copy["page"], copy["version"]), ("tree", "versions", 1))
        self.assertEqual(copy["detail"], "read")
        self.assertFalse({"pending", "outputs", "export_token", "reader",
                          "chat_note"} & set(copy))

        # Restart: the host store is empty again, the session keeps its identity.
        restart = Host()
        ops2 = make_ops(restart)
        restored = await recovery.get(ops2, ui.STATE)
        self.assertTrue(restored.exists)
        self.assertEqual(restored.value, copy)
        self.assertEqual(restored.version, 0)
        unpacked = ui.unpack(restored)
        self.assertEqual(unpacked["branches"][0]["notes"], ["证据一"])
        self.assertEqual(unpacked["versions"], state["versions"])
        self.assertEqual(unpacked["mode"], "tree")

        # After the restart a fresh write commits against the restored snapshot.
        bumped = await recovery.mutate(
            ops2, ui.STATE, lambda snap: dict(snap.value, page="papers"))
        self.assertEqual(bumped.version, 1)
        latest = restart.snaps[key_of(ui.STATE)].value
        self.assertEqual((latest["page"], latest["mode"]), ("papers", "tree"))
        self.assertEqual(latest["branches"][0]["notes"], ["证据一"])
        self.assertEqual(recovery.read(recovery.location(ops2, ui.STATE))["page"], "papers")

    async def test_conflict_is_retryable_and_never_overwrites_stale_state(self):
        host = Host()
        ops = make_ops(host)
        await recovery.mutate(ops, ui.STATE, lambda snap: dict(
            research(), page="tree", chat_note="旧"))
        await recovery.mutate(ops, ui.STATE, lambda snap: dict(snap.value, page="papers"))
        self.assertEqual(host.snaps[key_of(ui.STATE)].version, 2)

        # A stale writer is refused and the committed value stays intact.
        with self.assertRaises(recovery.StateConflict) as caught:
            await recovery.put(ops, ui.STATE, research(), expected_version=1)
        self.assertEqual(str(caught.exception), recovery.CONFLICT_NOTICE)
        self.assertEqual(host.snaps[key_of(ui.STATE)].value["page"], "papers")
        self.assertEqual(host.snaps[key_of(ui.STATE)].version, 2)

        # Another writer commits between read and write: mutate retries from a
        # fresh read and keeps both updates.
        def other_writer():
            bumped = copy.deepcopy(host.snaps[key_of(ui.STATE)])
            bumped.value["other"] = "kept"
            host.snaps[key_of(ui.STATE)] = StateSnapshot(
                True, bumped.value, bumped.version + 1)
            return NS(is_set=False)

        states = []
        calls = []

        async def once(host, ref, value, expected_version):
            calls.append(expected_version)
            if len(calls) == 1:
                return other_writer()
            snap = host.snap(ref)
            if expected_version != snap.version:
                return NS(is_set=False)
            host.snaps[key_of(ref)] = StateSnapshot(True, copy.deepcopy(value), snap.version + 1)
            return NS(is_set=True, version=snap.version + 1)

        host.write = once
        result = await recovery.mutate(ops, ui.STATE, lambda snap: (
            states.append(snap.value) or dict(snap.value, mine="yes")))
        self.assertEqual((result.version, calls), (4, [2, 3]))
        final = host.snaps[key_of(ui.STATE)].value
        self.assertEqual((final["other"], final["mine"], final["page"]),
                         ("kept", "yes", "papers"))
        self.assertEqual(states[0]["page"], "papers")
        self.assertNotIn("other", states[0])
        self.assertEqual(states[1]["other"], "kept")

        # At the event entry persistent conflicts surface as a retry notice
        # and leave the committed value untouched.
        plugin = ui.Research()
        receipt = NS(accepted=True)
        event = NS(event_input=NS(
            target=NS(slot_id=ui.PANEL, instance_key="notebook"),
            payload={"action_id": "page_evolve"}))
        remaining = [3]

        async def conflict_three_times(host, ref, value, expected_version):
            if remaining[0]:
                remaining[0] -= 1
                return NS(is_set=False)
            snap = host.snap(ref)
            if expected_version != snap.version:
                return NS(is_set=False)
            host.snaps[key_of(ref)] = StateSnapshot(True, copy.deepcopy(value), snap.version + 1)
            return NS(is_set=True, version=snap.version + 1)

        host.write = conflict_three_times
        before = host.snaps[key_of(ui.STATE)].value
        answer = await plugin.handle(event, ops, AsyncMock(return_value=receipt))
        self.assertIs(answer, receipt)
        self.assertEqual(remaining[0], 0)
        final = host.snaps[key_of(ui.STATE)].value
        self.assertEqual((final["page"], final["other"], final["mine"]),
                         ("papers", "kept", "yes"))
        self.assertEqual(final["chat_note"], recovery.CONFLICT_NOTICE)
        self.assertEqual(before["page"], "papers")
        ops.ui.render.assert_awaited()

    async def test_concurrent_writers_do_not_lose_updates(self):
        host = Host()
        ops = make_ops(host)
        await recovery.mutate(ops, ui.STATE, lambda snap: research())

        async def add(index):
            def change(snap):
                state = snap.value
                notes = list(state["branches"][0]["notes"]) + [f"点击 {index}"]
                branches = [dict(state["branches"][0], notes=notes)]
                return dict(state, branches=branches)
            return await recovery.mutate(ops, ui.STATE, change)

        results = await asyncio.gather(*(add(i) for i in range(5)))
        self.assertEqual([r.version for r in results], [2, 3, 4, 5, 6])
        final = host.snaps[key_of(ui.STATE)].value
        self.assertEqual(final["branches"][0]["notes"],
                         [f"点击 {i}" for i in range(5)])
        copy = recovery.read(recovery.location(ops, ui.STATE))
        self.assertEqual(copy["branches"][0]["notes"], final["branches"][0]["notes"])

    async def test_two_concurrent_clicks_apply_or_show_retry_notice(self):
        host = Host()
        ops = make_ops(host)
        state = research()
        state["page"] = "tree"
        await recovery.put(ops, ui.STATE, state, expected_version=0)
        self.assertEqual(host.snaps[key_of(ui.STATE)].version, 1)

        async def delayed(host, ref, value, expected_version):
            await asyncio.sleep(0)
            snap = host.snap(ref)
            if expected_version != snap.version:
                return NS(is_set=False)
            host.snaps[key_of(ref)] = StateSnapshot(True, copy.deepcopy(value), snap.version + 1)
            return NS(is_set=True, version=snap.version + 1)

        host.write = delayed
        plugin = ui.Research()
        receipt = NS(accepted=True)

        def click(action):
            target = NS(slot_id=ui.PANEL, instance_key="notebook")
            event = NS(event_input=NS(target=target, payload={"action_id": action}))
            return plugin.handle(event, ops, AsyncMock(return_value=receipt))

        first, second = await asyncio.gather(click("page_evolve"), click("page_papers"))
        self.assertIs(first, receipt)
        self.assertIs(second, receipt)
        final = host.snaps[key_of(ui.STATE)].value
        self.assertIn(final["page"], ("evolve", "papers"))
        self.assertEqual(host.snaps[key_of(ui.STATE)].version, 3)
        self.assertTrue(final.get("chat_note") in (None, recovery.CONFLICT_NOTICE))
        self.assertEqual(final["mode"], "tree")
        self.assertEqual(final["branches"][0]["name"], "主问题")
        self.assertEqual(recovery.read(recovery.location(ops, ui.STATE))["page"],
                         final["page"])

    async def test_recovery_copy_size_limit_32mib(self):
        host = Host()
        ops = make_ops(host)
        path = recovery.location(ops, ui.STATE)
        with self.assertRaisesRegex(ValueError, "checkpoint too large"):
            recovery.write(path, {"blob": "x" * (32 * 1024 ** 2)})
        self.assertFalse(path.exists())
        recovery.write(path, {"ok": True})
        self.assertEqual(recovery.read(path), {"ok": True})

        oversized = path.parent / "oversized.json"
        oversized.write_bytes(b"0" * (32 * 1024 ** 2 + 66))
        with self.assertRaisesRegex(ValueError, "oversized checkpoint"):
            recovery.read(oversized)
        tampered = path.read_bytes() + b"x"
        path.write_bytes(tampered)
        with self.assertRaisesRegex(ValueError, "invalid checksum"):
            recovery.read(path)

    def test_snapshot_size_limit_4mb(self):
        state = research()
        state["versions"] = [{"id": 1, "branch": 0, "text": "x" * 3_000_000}]
        item = continuity.snapshot(state, "s1")
        self.assertEqual(len(item["sha"]), 64)
        self.assertEqual(item["session"], lab.digest("s1"))
        state["versions"] = [{"id": 1, "branch": 0, "text": "x" * 4_000_001}]
        with self.assertRaisesRegex(LookupError, "研究进度超过 4 MB"):
            continuity.snapshot(state, "s1")

    async def test_continuity_keeps_ten_progress_saves_and_18mb(self):
        host = Host()
        ref = ui.graph_setting(make_ops(host))

        def state(note):
            s = research()
            s["branches"][0]["notes"] = [note]
            return s

        with patch.object(continuity, "host", AsyncMock(return_value=(ref, True, True))), \
                patch.object(continuity, "forbidden", lambda body: False):
            for i in range(10):
                ops = make_ops(host, session_id=f"save-{i}")
                reply = await continuity.perform(ops, state(f"进度 {i}"), "save")
                self.assertIn("已保存研究进度", reply)
            rows = host.snaps[key_of(ref)].value
            self.assertEqual(len(rows), 10)
            extra = make_ops(host, session_id="save-10")
            reply = await continuity.perform(extra, state("第十一份"), "save")
            self.assertEqual(reply, "进度已达到 10 份或 18 MB 的上限，请先忘记一份旧进度。")
            self.assertEqual(len(host.snaps[key_of(ref)].value), 10)
            forgotten = await continuity.perform(extra, state("x"), "drop:1")
            self.assertIn("已忘记这份进度", forgotten)
            self.assertEqual(len(host.snaps[key_of(ref)].value), 9)

            # Total stored bytes are also capped at 18 MB: each snapshot stays
            # under 4 MB, but the fifth pushes the shelf past the limit.
            big = Host()
            big_ref = ui.graph_setting(make_ops(big, user_id="u2"))
            with patch.object(continuity, "host", AsyncMock(return_value=(big_ref, True, True))):
                heavy = research()
                heavy["versions"] = [{"id": 1, "branch": 0, "text": "y" * 3_850_000}]
                for i in range(4):
                    ops = make_ops(big, session_id=f"big-{i}", user_id="u2")
                    reply = await continuity.perform(ops, copy.deepcopy(heavy), "save")
                    self.assertIn("已保存研究进度", reply)
                self.assertEqual(len(big.snaps[key_of(big_ref)].value), 4)
                overload = make_ops(big, session_id="big-4", user_id="u2")
                reply = await continuity.perform(overload, copy.deepcopy(heavy), "save")
                self.assertEqual(
                    reply, "进度已达到 10 份或 18 MB 的上限，请先忘记一份旧进度。")
                self.assertEqual(len(big.snaps[key_of(big_ref)].value), 4)

    def test_versions_keep_the_newest_64_and_drop_the_oldest(self):
        state = research()
        for i in range(70):
            lab.save(state, f"turn-{i}", f"answer {i}")
        versions = state["versions"]
        self.assertEqual(lab.VERSION_LIMIT, 64)
        self.assertEqual(len(versions), 64)
        self.assertEqual([v["id"] for v in versions], list(range(7, 71)))
        self.assertEqual(state["seq"], 70)
        self.assertEqual(versions[-1]["text"], "answer 69")
        self.assertEqual(versions[0]["previous"], lab.digest("answer 5"))
        self.assertEqual(versions[1]["previous"], versions[0]["sha"])
        self.assertFalse(lab.restore(state, 1))
        self.assertTrue(lab.restore(state, 63))
        self.assertEqual(len(state["versions"]), 64)
        self.assertEqual((state["versions"][-1]["id"], state["versions"][-1]["restored_from"]),
                         (71, 63))

    async def test_restart_restores_design_and_drops_approvals(self):
        host = Host()
        ops = make_ops(host)
        state = research()
        state["design"] = dict(id="d1", status="checking", step=3, auto=True,
                               launch=True, history=["已核对"], probe={"stage": 2})
        state.update(pending={"grant": True}, outputs={"f": ["a"]}, export_token="t")
        await recovery.put(ops, ui.STATE, state, expected_version=0)
        path = recovery.location(ops, ui.STATE)
        saved = recovery.read(path)
        self.assertEqual(saved["design"]["status"], "design")
        self.assertFalse(saved["design"]["auto"])
        self.assertNotIn("probe", saved["design"])
        self.assertNotIn("launch", saved["design"])
        self.assertEqual(saved["design"]["step"], 1)
        self.assertFalse({"pending", "outputs", "export_token"} & set(saved))

        restart = Host()
        ops2 = make_ops(restart)
        restored = await recovery.get(ops2, ui.STATE)
        self.assertTrue(restored.exists)
        design = ui.unpack(restored)["design"]
        self.assertEqual(design["status"], "design")
        self.assertEqual(design["error"], "上次验证已中断。请重新验证，搜索尚未启动。")
        self.assertTrue(design["restoredDesign"])
        self.assertFalse(design["auto"])

