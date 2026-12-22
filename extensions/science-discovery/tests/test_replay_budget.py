"""Replay budget payload semantics: overview fields and three budget bars (K1/K3/K8).

The replay page answers "was this run worth it" at the top: best score vs the
baseline, valid candidates of the total, generations, algorithm and model
tokens. The budget block is three rows — tokens, elapsed time, nodes — each
red when over its limit and "未知" when the data is missing.
"""

import unittest

from package.plugins.research import search_service


def job(**overrides):
    base = dict(
        id="j1",
        objective="目标",
        method="puct",
        nodes=[
            dict(index=0, parent=None, score=0.5, text="base"),
            dict(index=1, parent=0, score=0.7, text="cand"),
        ],
        winner=1,
        calls=6,
    )
    base.update(overrides)
    return base


def replay_with_budget(run):
    # search_service.replay must carry the budget block for the page.
    result = search_service.replay(run)
    assert "budget" in result, "replay result has no budget block"
    return result


class ReplayBudgetTests(unittest.TestCase):
    def _replay(self, run):
        return replay_with_budget(run)

    def test_budget_carries_tokens_and_limits(self):
        run = dict(
            method="puct",
            judged=[job(modelTokens=1200, budget=dict(maxTokens=600_000, timeoutSeconds=7200))],
        )
        budget = self._replay(run)["budget"]
        self.assertEqual(budget["modelTokens"], 1200)
        self.assertEqual(budget["maxTokens"], 600_000)
        self.assertEqual(budget["timeoutSeconds"], 7200)

    def test_missing_usage_reports_unknown_not_zero(self):
        run = dict(method="puct", judged=[job(budget=dict(maxTokens=600_000, timeoutSeconds=7200))])
        budget = self._replay(run)["budget"]
        self.assertIsNone(budget["modelTokens"])

    def test_node_limit_counts_nodes_over_baseline(self):
        run = dict(
            method="puct",
            judged=[job(budget=dict(maxTokens=600_000, timeoutSeconds=7200))],
        )
        budget = self._replay(run)["budget"]
        # The node bar measures the search size: all evaluated nodes.
        self.assertEqual(budget["nodes"], 2)

    def test_over_limit_marks_red(self):
        run = dict(
            method="puct",
            judged=[job(modelTokens=700_000, budget=dict(maxTokens=600_000, timeoutSeconds=7200))],
        )
        budget = self._replay(run)["budget"]
        self.assertTrue(budget["overTokens"])

    def test_over_nodes_marks_red(self):
        many = [dict(index=i, parent=None, score=0.1, text="x") for i in range(3000)]
        run = dict(
            method="puct",
            judged=[job(nodes=many, budget=dict(maxTokens=600_000, timeoutSeconds=7200))],
        )
        budget = self._replay(run)["budget"]
        self.assertTrue(budget["overNodes"])

    def test_elapsed_seconds_reported_when_known(self):
        run = dict(
            method="puct",
            judged=[job(
                modelTokens=10,
                budget=dict(maxTokens=600_000, timeoutSeconds=7200),
                elapsedSeconds=95.0,
            )],
        )
        budget = self._replay(run)["budget"]
        self.assertEqual(budget["elapsedSeconds"], 95.0)

    def test_missing_elapsed_is_unknown(self):
        run = dict(method="puct", judged=[job(budget=dict(maxTokens=600_000, timeoutSeconds=7200))])
        budget = self._replay(run)["budget"]
        self.assertIsNone(budget["elapsedSeconds"])


class OverviewTests(unittest.TestCase):
    def _replay(self, run):
        return replay_with_budget(run)
    def test_overview_summary_fields(self):
        run = dict(
            method="puct",
            judged=[job(modelTokens=1200, budget=dict(maxTokens=600_000, timeoutSeconds=7200))],
        )
        result = self._replay(run)
        # The overview answers: best vs baseline, valid of total, algorithm.
        self.assertEqual(result["overview"]["bestScore"], 0.7)
        self.assertEqual(result["overview"]["baselineScore"], 0.5)
        self.assertEqual(result["overview"]["validNodes"], 2)
        self.assertEqual(result["overview"]["totalNodes"], 2)
        self.assertEqual(result["overview"]["generations"], 1)
        self.assertEqual(result["overview"]["algorithm"], "puct")
        self.assertEqual(result["overview"]["modelTokens"], 1200)


if __name__ == "__main__":
    unittest.main()
