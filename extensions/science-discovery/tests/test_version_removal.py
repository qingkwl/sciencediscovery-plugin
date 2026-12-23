"""Version removal and projected-graph sync (D7, PLG-EVOLVE-MEM-01).

The memory-graph plugin projects its graph from ``state['versions']`` by
rebuilding on every render (memory.project). Deleting a version record must
therefore remove the node and its edges on the next rebuild, keep reports
that cite it readable as "not found", report the outcome honestly (upstream
delete_node_graph's done/rejected semantics), and require the same two-step
token confirmation evidence withdrawal uses.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from package.plugins.research import lab, memory, report_refs


def make_state(versions=2):
    state = {
        "mode": "report",
        "branches": [
            {"name": "主问题", "notes": ["note one", "note two"]},
            {"name": "分支二", "notes": [], "parent": 0},
        ],
        "active": 0,
        "memory_center": "b0",
        "versions": [],
        "seq": 0,
    }
    for i in range(versions):
        state["seq"] += 1
        state["versions"].append(dict(
            id=state["seq"], branch=0, turn=f"t{i}", previous=None if not i else f"sha{i-1}",
            path=["主问题"], time="2026-12-23T00:00:00+00:00",
            text=f"version body {i}", sha=lab.digest(f"version body {i}"),
            stage="report", sources=[], tools=[], cut=False,
            file=f"outputs/report{i}.md", inputs=[],
        ))
    return state


class RemoveVersion(unittest.TestCase):
    def test_graph_loses_node_and_edges_after_removal(self):
        state = make_state(3)
        before = memory.project(state)
        self.assertIn("v2", {n["key"] for n in before["nodes"]})
        self.assertTrue(lab.remove_version(state, 2))
        after = memory.project(state)
        keys = {n["key"] for n in after["nodes"]}
        self.assertNotIn("v2", keys)
        self.assertIn("v1", keys)
        self.assertIn("v3", keys)
        # "下一版" chain rebuilds around the deleted node.
        edges = {tuple(e) for e in after["edges"]}
        self.assertNotIn(("v2", "v3", "下一版"), edges)
        self.assertIn(("v1", "v3", "下一版"), edges)

    def test_report_citing_deleted_version_reads_not_found(self):
        state = make_state(2)
        report = dict(state["versions"][1])
        report.update(
            # reader() only builds references for reports that carry frozen
            # file claims (see report_refs.reader's gate).
            file_claims=[dict(text="claim one", aliases=["artifact1"])],
            reference_schema=1, sources=[], citations=[],
            inputs=[dict(id=1, sha=state["versions"][0]["sha"], sourcefile=False,
                         alias="artifact1")],
            branch=0, id=2,
        )
        reader = report_refs.reader(state, report)
        ref = next(r for r in reader["references"] if r["label"] == "artifact1")
        self.assertNotIn("error", ref)
        self.assertTrue(lab.remove_version(state, 1))
        reader = report_refs.reader(state, report)
        ref = next(r for r in reader["references"] if r["label"] == "artifact1")
        self.assertIn("error", ref)

    def test_outcome_is_honest(self):
        state = make_state(2)
        # Wrong branch (v2 belongs to branch 0; claim it from branch 1).
        state["active"] = 1
        self.assertFalse(lab.remove_version(state, 1))
        state["active"] = 0
        # Unknown id.
        self.assertFalse(lab.remove_version(state, 99))
        # Last surviving record is refused.
        state2 = make_state(1)
        self.assertFalse(lab.remove_version(state2, 1))

    def test_memory_center_focus_reset(self):
        state = make_state(2)
        state["memory_center"] = "v1"
        self.assertTrue(lab.remove_version(state, 1))
        self.assertEqual(state["memory_center"], "b0")


class VersionChangeToken(unittest.TestCase):
    def state_and_version(self, versions=2):
        state = make_state(versions)
        state.update(page="versions", detail="read", version=state["versions"][0]["id"])
        return state, state["versions"][0]

    def test_ask_then_remove_round_trip(self):
        state, v = self.state_and_version()
        token = report_refs.version_token(state, v)
        self.assertTrue(report_refs.version_change(state, "version_ask_" + token))
        pending = state["version_confirmation"]
        self.assertTrue(pending["expires"])
        self.assertTrue(report_refs.version_change(
            state, "version_remove_" + pending["nonce"]))
        self.assertNotIn(v, state["versions"])
        self.assertNotIn("version_confirmation", state)

    def test_cancel_and_stale_nonce(self):
        state, v = self.state_and_version()
        token = report_refs.version_token(state, v)
        self.assertTrue(report_refs.version_change(state, "version_ask_" + token))
        pending = state["version_confirmation"]
        self.assertTrue(report_refs.version_change(state, "version_cancel"))
        self.assertNotIn("version_confirmation", state)
        self.assertFalse(report_refs.version_change(
            state, "version_remove_" + pending["nonce"]))
        self.assertIn(v, state["versions"])

    def test_wrong_page_or_token_rejected(self):
        state, v = self.state_and_version()
        self.assertFalse(report_refs.version_change(state, "version_ask_" + "x" * 32))
        state.update(page="tree")
        token = report_refs.version_token(state, v)
        self.assertFalse(report_refs.version_change(state, "version_ask_" + token))
        self.assertNotIn("version_confirmation", state)

    def test_last_version_ask_refused(self):
        state, v = self.state_and_version(versions=1)
        token = report_refs.version_token(state, v)
        self.assertFalse(report_refs.version_change(state, "version_ask_" + token))
        self.assertNotIn("version_confirmation", state)


if __name__ == "__main__":
    unittest.main()
