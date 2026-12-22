"""Artifact registration tests, aligned with SD upstream manager.test.ts semantics."""

import unittest

from package.plugins.research.artifacts import (
    ArtifactManager,
    artifact_media_type,
    classify_scientific_artifact,
)


def make_manager(saved, catalog_calls):
    def put_workspace_file(workspace_root, path):
        return {"hash": "a" * 64, "size": 12}

    def create_version(input):
        saved.update(input)
        return {"artifact": {"id": "a"}, "version": {"id": "v", "mediaType": input["mediaType"]}}

    def counting_create_version(input):
        catalog_calls.append(input)
        return {"artifact": {"id": "a"}, "version": {"id": "v"}}

    return (
        ArtifactManager(put_workspace_file, create_version),
        ArtifactManager(put_workspace_file, counting_create_version),
    )


class RegisterWorkspaceArtifactTests(unittest.TestCase):
    def test_classifies_and_persists_through_domain_ports(self):
        saved = {}
        manager, _ = make_manager(saved, [])
        manager.register_workspace_artifact(path="reports/final.md", sessionId="s", workspaceRoot="/w")
        self.assertEqual(saved["kind"], "markdown")
        self.assertEqual(saved["mediaType"], "text/markdown")
        self.assertEqual(saved["origin"], "user_upload")
        self.assertNotIn("forceNewVersion", saved, "a normal publish leaves the new-version override off")

        manager.register_workspace_artifact(
            forceNewVersion=True, path="reports/final.md", sessionId="s", workspaceRoot="/w"
        )
        self.assertIs(saved["forceNewVersion"], True, "an annotation-only republish can request a new number")

    def test_logical_name_and_source_path_default_to_path(self):
        saved = {}
        manager, _ = make_manager(saved, [])
        manager.register_workspace_artifact(path="reports/final.md", sessionId="s", workspaceRoot="/w")
        self.assertEqual(saved["logicalName"], "reports/final.md")
        self.assertEqual(saved["sourcePath"], "reports/final.md")

    def test_candidate_validation_runs_before_catalog_port(self):
        content = {"hash": "a" * 64, "size": 12}
        catalog_calls = []
        _, counting = make_manager({}, catalog_calls)

        def before_create_version(candidate):
            if candidate["content"] != content or candidate["kind"] != "markdown":
                raise AssertionError("candidate mismatch")
            raise RuntimeError("citation precondition failed")

        with self.assertRaisesRegex(RuntimeError, "citation precondition failed"):
            counting.register_workspace_artifact(
                path="report.md",
                sessionId="s",
                workspaceRoot="/w",
                beforeCreateVersion=before_create_version,
            )
        self.assertEqual(len(catalog_calls), 0)


class ArtifactMediaTypeTests(unittest.TestCase):
    def test_conservative_binary_fallback(self):
        self.assertEqual(artifact_media_type("model.pdb"), "chemical/x-pdb")
        self.assertEqual(artifact_media_type("result.unknown"), "application/octet-stream")

    def test_classify_scientific_artifact(self):
        self.assertEqual(classify_scientific_artifact("data/table.csv"), "dataset")
        self.assertEqual(classify_scientific_artifact("lab/5FHC.pdb"), "structure")
        self.assertEqual(classify_scientific_artifact("notes.md"), "markdown")
        self.assertEqual(classify_scientific_artifact("out/bag.structure.json"), "structure")
        self.assertIsNone(classify_scientific_artifact("model/weights.unknown"))
        self.assertEqual(classify_scientific_artifact("reports/final.md") or "other", "markdown")


if __name__ == "__main__":
    unittest.main()
