"""Group 1: science-research-team skill resources must carry the SD workflow."""
import unittest
from pathlib import Path

SKILL_DIR = (
    Path(__file__).resolve().parent.parent
    / "package" / "plugins" / "research" / "resources" / "skills"
    / "science-research-team"
)
WORKFLOW = SKILL_DIR / "references" / "workflow.md"
PRINCIPLES = SKILL_DIR / "references" / "analysis-principles.md"


class SkillResources(unittest.TestCase):
    def test_skill_md_carries_sd_methodology(self):
        text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        # Five-step methodology keywords.
        for keyword in (
            "Coarse-grained intent parsing",
            "Knowledge domain",
            "Data domain",
            "Report writing",
            "Final delivery",
        ):
            self.assertIn(keyword, text)
        # Three core principles.
        for keyword in ("User-centric", "Workflow adherence", "Domain separation"):
            self.assertIn(keyword, text)
        # Quality bar clauses.
        for keyword in ("ACCEPT_AND_PROCEED", "max_engineer_evaluator_iterations", "Quality Bar"):
            self.assertIn(keyword, text)
        # Delegation verbs point at the host runtime, not SD's `task`.
        self.assertIn("subagent_spawn", text)
        self.assertNotIn("`task`", text)

    def test_workflow_reference_present_and_structured(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        for keyword in (
            "ACCEPT_AND_PROCEED",
            "REVISE_AND_RETRY",
            "DATA INCOMPLETE",
            "mermaid",
            "max_engineer_evaluator_iterations",
        ):
            self.assertIn(keyword, text)
        # The dispatch table maps roles to plugin-side types.
        for role in (
            "sd-literature-searcher",
            "sd-evidence-extractor",
            "sd-code-engineer",
            "sd-result-evaluator",
            "sd-report-writer",
        ):
            self.assertIn(role, text)
        # Original tool name must be replaced at dispatch sites.
        self.assertNotIn("`task`", text)
        self.assertNotIn("specialistId", text)

    def test_analysis_principles_reference_present(self):
        text = PRINCIPLES.read_text(encoding="utf-8")
        for keyword in ("Filter-first", "Method-fidelity", "Population & Object Validation"):
            self.assertIn(keyword, text)

    def test_files_declare_sd_provenance(self):
        for path in (SKILL_DIR / "SKILL.md", WORKFLOW, PRINCIPLES):
            self.assertIn("Adapted from ScienceDiscovery", path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
