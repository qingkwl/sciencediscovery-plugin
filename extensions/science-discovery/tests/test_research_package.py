"""Contract tests for SD Desktop evidence-only .sdresearch imports."""
import io
import json
from pathlib import Path
import sys
import tarfile
import unittest
import unittest.mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from package.plugins.research import design, evidence, experiment, lab, recovery


class PackageLimitConstants(unittest.TestCase):
    """I2: export limits mirror upstream packages/research-package (SD)."""

    def test_entry_metadata_and_package_limits_match_sd(self):
        self.assertEqual(evidence.RESEARCH_PACKAGE_MAX_ENTRIES, 100_000)
        self.assertEqual(evidence.RESEARCH_PACKAGE_MAX_METADATA_BYTES, 64 * 1024 * 1024)
        self.assertEqual(evidence.RESEARCH_PACKAGE_MIN_MAX_BYTES, 64 * 1024 * 1024)
        self.assertEqual(evidence.RESEARCH_PACKAGE_MAX_MAX_BYTES, 8 * 1024 * 1024 * 1024 - 1)
        self.assertEqual(evidence.TAR_MAX_ENTRY_BYTES, 8 * 1024 * 1024 * 1024 - 1)

    def test_archive_raises_over_entry_limit(self):
        state = dict(mode="tree", active=0, branches=[dict(name="Q", notes=[])])
        with unittest.mock.patch.object(evidence, "RESEARCH_PACKAGE_MAX_ENTRIES", 2):
            with self.assertRaises(evidence.ResearchPackageLimitError):
                evidence.archive(state, "session")


class DeterministicExportTests(unittest.TestCase):
    """I3: same state, same bytes — the export order is stable."""

    def setUp(self):
        self.state = dict(mode="tree", active=0, branches=[dict(name="Q", notes=[])])
        for name in ("b.py", "a.md", "c.json"):
            lab.save(self.state, name, name, source=name)

    def test_tar_member_order_is_deterministic(self):
        first = evidence.archive(self.state, "t")
        second = evidence.archive(dict(self.state), "t")
        names = lambda raw: [
            m.name for m in tarfile.open(fileobj=io.BytesIO(raw)).getmembers()
            if m.name not in ("manifest.json", "records.json", "README.md")
        ]
        self.assertEqual(names(first), sorted(names(first)))
        self.assertEqual(names(first), names(second))


def unpack(state, reproduce=None):
    raw = evidence.archive(state, "session", reproduce=reproduce)
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        records = json.load(archive.extractfile("records.json"))
        files = {f["path"]: archive.extractfile("objects/" + f["objectPath"]).read()
                 for f in records["sessions"][0]["workspace"]}
    return records["artifacts"], files


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.state = dict(mode="tree", active=0, branches=[dict(name="Q", notes=[])])
        self.draft = dict(metric="loss", direction="minimize", bounds=[0, 100],
                          contract="test", baseline="def f(): return 1",
                          evaluator="# private-grader")
        self.hashes = [design.digest(self.draft), lab.digest(self.draft["baseline"]),
                       lab.digest(self.draft["evaluator"])]

    def record(self):
        d = dict(kind="program", metric="loss", direction="minimize", ix=0, id="a",
                 draft=self.draft, hashes=self.hashes, input="会话实验草案")
        code = "def f(): return 0"
        job = dict(id="test", winner=1, metric="loss", direction="minimize", method="puct",
                   scorecard="card", model="test", test=[1, 0], calls=1, provider="model",
                   nodes=[dict(index=0, text=self.draft["baseline"], sha=self.hashes[1]),
                          dict(index=1, score=1, text=code, sha=lab.digest(code))],
                   files=dict(zip(["会话实验草案", "baseline.py", "evaluate.py"], self.hashes)))
        experiment.save(self.state, d, job)
        return self.state["versions"][-1]

    def test_version_sources_are_exact_and_bound_to_the_saved_job(self):
        from package.plugins.research import extension as ui
        from types import SimpleNamespace

        self.state = ui.unpack(SimpleNamespace(exists=False))
        v = self.record()
        self.state.update(page="versions", detail="trace", version=v["id"])
        sources, meta = evidence.reproduction(self.state, v)
        prefix = f"source_view_{v['id']}_test_"
        for name, source in {"run.json": evidence.encode(meta).decode(), **sources}.items():
            self.assertTrue(ui.update(self.state, prefix + name.split(".")[0], None))
            ref = self.state["reader"]
            self.assertEqual(ui.saved_source(self.state, ref), dict(name=name, content=source))
            for changes in [dict(job="other"), dict(version=66), dict(sha=""), dict(source="../file")]:
                self.assertEqual(ui.saved_source(self.state, dict(ref, **changes)), {})
        self.assertFalse(ui.update(self.state, prefix + "../file", None))
        self.assertFalse(ui.update(self.state, prefix.replace("_test_", "_older_") + "diff", None))
        v["text"] += "# tampered"
        self.assertEqual(ui.saved_source(self.state, ref), {})
        self.assertFalse(ui.update(self.state, prefix + "diff", None))

    def test_first_version_can_compare_to_its_own_verified_baseline(self):
        from package.plugins.research import extension as ui
        from types import SimpleNamespace

        self.state = ui.unpack(SimpleNamespace(exists=False))
        v = self.record()
        self.state.update(page="versions", detail="trace", version=v["id"])
        key = f"source_view_{v['id']}_test_diff"
        self.assertTrue(ui.update(self.state, key, None))
        self.assertEqual(self.state["detail"], "diff")
        self.assertFalse(ui.update(self.state, key, None))
        base = dict(text=self.draft["baseline"])
        comparison = str(ui.version_changes(self.state, base, v))
        for word in ("实验基线", "return 1", "return 0"):
            self.assertIn(word, comparison)

    def test_desktop_copy_uses_raw_digest_and_utf8_size(self):
        lab.save(self.state, "one", "研究记录")
        raw = evidence.archive(self.state, "copy")
        with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
            records = json.load(archive.extractfile("records.json"))
            for row in records["sessions"][0]["workspace"]:
                self.assertEqual(row["objectPath"], row["checksum"])
                content = archive.extractfile("objects/" + row["objectPath"]).read()
                self.assertEqual(row["size"], len(content))
                self.assertNotIn("sizeBytes", row)
            self.assertEqual(records["artifacts"][0]["versions"][0]["content"],
                             {"hash": lab.digest("研究记录"), "size": len("研究记录".encode())})

    def test_same_name_in_separate_branches(self):
        lab.save(self.state, "a", "first", source="candidate.py")
        lab.fork(self.state, "another")
        self.state["active"] = 1
        lab.save(self.state, "b", "second", source="candidate.py")
        a, b = unpack(self.state)[0]
        self.assertNotEqual(a["title"], b["title"])
        self.assertNotIn("baseVersionId", b["versions"][0])

    def test_native_preview_paths_and_media(self):
        for name, kind, mime in (("x.py", "other", "text/x-python"),
                                 ("x.PDB", "structure", "chemical/x-pdb"),
                                 ("a.csv", "dataset", "text/csv"),
                                 ("x.json", "json", "application/json")):
            lab.save(self.state, name, "data", source=name)
            items, files = unpack(self.state)
            item = items[-1]
            row = item["versions"][0]
            self.assertEqual((item["kind"], row["mediaType"]), (kind, mime))
            self.assertEqual(row["sourcePath"], f"research/version-{len(items):04d}." + name.split(".")[-1].lower())
            self.assertEqual(files[row["sourcePath"]], b"data")
        lab.save(self.state, "evil", "plain", source="../../not-a-path.html")
        item = unpack(self.state)[0][-1]
        self.assertEqual(item["versions"][0]["sourcePath"], "research/version-0005.md")

    def test_catalog_attachments_match_verified_bytes(self):
        v = self.record()
        s = recovery.clean(self.state)
        ordinary, _ = unpack(s)
        self.assertFalse(any("experiment/" in a["name"] for a in ordinary))
        artifacts, files = unpack(s, evidence.reproduction(s, v))
        refs = {a["name"]: a["versions"][0] for a in artifacts if "experiment/" in a["name"]}
        self.assertEqual(set(refs), {k for k in files if "experiment/" in k})
        self.assertEqual(len(refs), 4)
        for key,row in refs.items():
            self.assertEqual(row["sourcePath"], key)
            self.assertEqual(row["objectPath"], lab.digest(files[key].decode()))
            self.assertEqual(row["content"]["size"],len(files[key]))

    def test_fork_lineage_uses_actual_seed(self):
        for i in range(3):
            lab.save(self.state, str(i), str(i), source="x.py")
            self.state["versions"][-1]["judgment"] = {"scorecard": "same"}
        for n,code in [(1,"other"),(2,"0")]:
            self.state["versions"][n]["judgment"]["baselineSource"] = {"version":1,"sha":lab.digest(code)}
        items, _ = unpack(self.state)
        a,b,c = items[0]["versions"]
        self.assertNotIn("baseVersionId", b)
        self.assertEqual(c["baseVersionId"],a["id"])

    def test_artifact_numbers_and_lineage(self):
        s = self.state
        for turn, name in enumerate(["first.md", "other.md", "first.md"], 1):
            lab.save(s, str(turn), "same bytes", source=name)
        s["versions"][1]["inputs"] = [dict(id=1, sha=lab.digest("same bytes")),
                                      dict(id=1, sha="wrong")]
        artifacts, files = unpack(s)
        a, b = artifacts
        v1, v3 = a["versions"]
        self.assertEqual([v1["version"], v3["version"], a["currentVersion"]], [1, 3, 3])
        self.assertEqual(v1["objectPath"], v3["objectPath"])
        self.assertEqual(v3["baseVersionId"], v1["id"])
        self.assertEqual(b["versions"][0]["inputArtifactVersionIds"], [v1["id"]])
        self.assertEqual(files[v3["sourcePath"]], b"same bytes")

    def test_import_aliases_pin_local_revision_and_ignore_missing_targets(self):
        from package.plugins.research import report_files, report_refs
        s = self.state
        s["mode"] = "report"
        report_files.freeze(s, "uploads/input.txt", "first")
        lab.save(s, "note", "previous")
        report_files.freeze(s, "uploads/input.txt", "second")
        frozen = report_refs.capture(s)
        lab.save(s, "report", "[sourcefile1] [artifact1] [sourcefile2]")
        report = s["versions"][-1]
        report.update(frozen)
        def links():
            items, _ = unpack(s)
            refs = items[1]["versions"][-1].get("references", [])
            return [(r["label"],r["id"],r["version"]) for r in refs]
        self.assertEqual(links(), [("sourcefile1","result-1",1), ("artifact1","result-2",1),
                                   ("sourcefile2","result-1",2)])
        report["inputs"][0]["sha"] = "0"*64
        self.assertEqual(links()[0], ("artifact1","result-2",1))
        self.assertEqual(links()[1], ("sourcefile2","result-1",2))
        report.pop("reference_schema")
        self.assertFalse(links())

    def test_partial_text_not_imported_as_full_artifact(self):
        lab.save(self.state, "a", "x" * 50001)
        artifacts, files = unpack(self.state)
        self.assertEqual(artifacts, [])
        self.assertTrue(json.loads(files["research/history.json"])[0]["cut"])

    def test_source_export_requires_selection_and_verified_hashes(self):
        v = self.record()
        s = recovery.clean(self.state)
        self.assertNotIn("design", s)
        _, files = unpack(s)
        self.assertNotIn(b"private-grader", b"".join(files.values()))
        verified = evidence.reproduction(s, v)
        self.assertIsNotNone(verified)
        _, files = unpack(s, verified)
        self.assertEqual(files["research/experiment/evaluate.py"], b"# private-grader")
        self.assertEqual(json.loads(files["research/experiment/run.json"])["shards"], [9, 6])
        self.assertIsNone(evidence.reproduction(s, dict(v, text="changed")))
        self.assertIsNone(evidence.reproduction(s, dict(v, cut=True)))
        s["export_drafts"][self.hashes[0]]["evaluator"] += " changed"
        self.assertIsNone(evidence.reproduction(s, v))

    def test_missing_and_project_sources_do_not_offer_reproduction(self):
        v = self.record()
        self.assertIsNone(evidence.reproduction({}, v))
        j = v["judgment"]
        j["files"]["project.json"] = j["files"].pop("会话实验草案")
        self.assertIsNone(evidence.reproduction(self.state, v))

    def test_export_refuses_entry_ceiling_before_writing(self):
        from unittest.mock import patch
        from package.plugins.research import evidence
        with patch.object(evidence, "RESEARCH_PACKAGE_MAX_ENTRIES", 2), \
             patch.object(evidence.tarfile, "open") as opened:
            with self.assertRaises(ValueError) as caught:
                evidence.archive(self.state, "session")
            opened.assert_not_called()
        self.assertTrue(str(caught.exception))
        with patch.object(evidence, "RESEARCH_PACKAGE_MAX_ENTRIES", 5):
            raw = evidence.archive(self.state, "session")
        self.assertGreater(len(raw), 0)

    def test_export_refuses_oversized_records_metadata(self):
        from unittest.mock import patch
        from package.plugins.research import evidence
        with patch.object(evidence, "RESEARCH_PACKAGE_MAX_METADATA_BYTES", 10), \
             patch.object(evidence.tarfile, "open") as opened:
            with self.assertRaises(ValueError) as caught:
                evidence.archive(self.state, "session")
            opened.assert_not_called()
        self.assertTrue(str(caught.exception))

    def test_export_refuses_package_over_total_cap(self):
        from unittest.mock import patch
        from package.plugins.research import evidence
        with patch.object(evidence, "RESEARCH_PACKAGE_DEFAULT_MAX_BYTES", 1024), \
             patch.object(evidence.tarfile, "open") as opened:
            with self.assertRaises(ValueError) as caught:
                evidence.archive(self.state, "session")
            opened.assert_not_called()
        self.assertTrue(str(caught.exception))

    def test_export_refuses_oversized_single_file(self):
        from unittest.mock import patch
        from package.plugins.research import evidence
        with patch.object(evidence, "RESEARCH_PACKAGE_MAX_FILE_BYTES", 5), \
             patch.object(evidence.tarfile, "open") as opened:
            with self.assertRaises(ValueError) as caught:
                evidence.archive(self.state, "session")
            opened.assert_not_called()
        self.assertTrue(str(caught.exception))

    def test_research_package_env_override_falls_back_on_bad_value(self):
        from unittest.mock import patch
        from package.plugins.research import evidence
        mib = 1024 * 1024
        default = evidence.RESEARCH_PACKAGE_DEFAULT_MAX_BYTES
        with patch.dict("os.environ", {evidence.RESEARCH_PACKAGE_MAX_BYTES_ENV: ""}):
            self.assertEqual(evidence.resolve_max_bytes(), default)
        self.assertEqual(evidence.resolve_max_bytes(""), default)
        for bad in ("not-a-number", "5g", "1", "1.5", str(9 * 1024 ** 3), str(999 * 1024 ** 3)):
            self.assertEqual(evidence.resolve_max_bytes(bad), default)
        self.assertEqual(evidence.resolve_max_bytes(str(64 * mib)), 64 * mib)
        self.assertEqual(evidence.resolve_max_bytes(str(8 * 1024 ** 3 - 1)), 8 * 1024 ** 3 - 1)
        with patch.dict("os.environ", {evidence.RESEARCH_PACKAGE_MAX_BYTES_ENV: str(64 * mib)}):
            self.assertEqual(evidence.resolve_max_bytes(), 64 * mib)


    def test_refusal_never_prints_limit_as_exceeded_size(self):
        import re
        from package.plugins.research import evidence
        mib = 1024 * 1024
        limit_bytes = 64 * mib
        for over in (1, 512 * 1024, mib - 1):
            message = evidence.research_package_metadata_too_large_message(limit_bytes + over, True)
            shown = re.search(r"将写出 (\d+) MiB", message)
            limit = re.search(r"不能超过 (\d+) MiB", message)
            self.assertIsNotNone(shown, message)
            self.assertIsNotNone(limit, message)
            self.assertGreater(int(shown.group(1)), int(limit.group(1)), message)

    def test_metadata_refusal_does_not_mention_full_trajectory(self):
        from package.plugins.research import evidence
        mib = 1024 * 1024
        neutral = evidence.research_package_metadata_too_large_message(64 * mib + 1)
        self.assertIn("缩小选择范围", neutral)
        self.assertNotIn("完整轨迹", neutral)
        with_trajectory = evidence.research_package_metadata_too_large_message(64 * mib + 1, True)
        self.assertIn("完整轨迹", with_trajectory)

    def test_refusal_messages_name_limits_without_over_value(self):
        from unittest.mock import patch
        from package.plugins.research import evidence
        self.assertEqual(evidence.RESEARCH_PACKAGE_MAX_ENTRIES, 100_000)
        self.assertEqual(evidence.RESEARCH_PACKAGE_MAX_FILE_BYTES, 32 * 1024 ** 3)
        self.assertEqual(evidence.RESEARCH_PACKAGE_MAX_METADATA_BYTES, 64 * 1024 ** 2)
        self.assertEqual(evidence.RESEARCH_PACKAGE_DEFAULT_MAX_BYTES, 5 * 1024 ** 3)
        self.assertIn("5 GiB", evidence.research_package_too_large_message())
        self.assertIn("100000", evidence.research_package_entries_too_large_message())
        self.assertIn("32 GiB", evidence.research_package_file_too_large_message())
        self.assertIn("64 MiB", evidence.research_package_metadata_too_large_message(64 * 1024 ** 2 + 1))
        with patch.object(evidence, "RESEARCH_PACKAGE_MAX_ENTRIES", 2), \
             patch.object(evidence.tarfile, "open") as opened:
            with self.assertRaises(ValueError) as caught:
                evidence.archive(self.state, "session")
            opened.assert_not_called()
        self.assertIn("2", str(caught.exception))
        self.assertNotIn("5", str(caught.exception))
    def test_producer_version_follows_manifest(self):
        manifest = json.loads(
            (Path(__file__).resolve().parents[1] / "package/plugins/research/manifest.json")
            .read_text(encoding="utf-8")
        )["package"]["version"]
        raw = evidence.archive(self.state, "producer")
        with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
            producer = json.load(archive.extractfile("manifest.json"))["producer"]
        self.assertEqual(producer["version"], manifest)
        self.assertEqual(producer["pluginVersion"], manifest)
        self.assertEqual(producer["product"], "ScienceDiscovery")
        self.assertEqual(producer["plugin"], "science.discovery.native")
        self.assertEqual(evidence.PACKAGE_VERSION, manifest)

    def test_archive_is_deterministic_with_fixed_created_at(self):
        first = evidence.archive(
            self.state, "deterministic", created_at="2026-01-01T00:00:00+00:00"
        )
        second = evidence.archive(
            self.state, "deterministic", created_at="2026-01-01T00:00:00+00:00"
        )
        self.assertEqual(first, second)
        with tarfile.open(fileobj=io.BytesIO(first)) as archive:
            manifest = json.load(archive.extractfile("manifest.json"))
        self.assertEqual(manifest["createdAt"], "2026-01-01T00:00:00+00:00")

    def test_archive_default_created_at_is_current(self):
        raw = evidence.archive(self.state, "default-time")
        with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
            manifest = json.load(archive.extractfile("manifest.json"))
        self.assertRegex(
            manifest["createdAt"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00$"
        )


class ProjectPackage(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        self.manifest = json.dumps(dict(
            baseline="src/base.py", evaluator="grader.py", objective="Measure loss",
            metric="loss", direction="minimize", candidates=["trial.py"],
        ))
        self.data = {"work/run.json": self.manifest, "work/src/base.py": "base",
                     "work/grader.py": "private-evaluator"}
        files = {"work/run.json": lab.digest(self.manifest), "src/base.py": lab.digest("base"),
                 "grader.py": lab.digest("private-evaluator"), "trial.py": lab.digest("trial")}
        self.v = dict(file="candidate.py", id=3, text="trial", sha=lab.digest("trial"),
                      judgment=dict(method="open", sample="work/run.json", files=files,
                                    id="1"*32, test=[1, 0], winner=1, scorecard="score",
                                    metric="loss", direction="minimize",
                                    nodes=[dict(index=1, sha=lab.digest("trial"))]))
        self.action = evidence.project_action(self.v)
        async def read(path):
            return dict(status="ready", file={"content": self.data[path]})
        self.ops = SimpleNamespace(session=SimpleNamespace(read_file=AsyncMock(side_effect=read)))

    async def test_export_only_verified_project_inputs(self):
        self.assertTrue(self.action)
        self.assertIsNone(evidence.reproduction({}, self.v))
        self.ops.session.read_file.assert_not_called()
        src, meta = await evidence.project_reproduction(self.ops, self.v, self.action)
        self.assertEqual(self.ops.session.read_file.await_count, 3)
        self.assertEqual(src, {"baseline.py": "base", "evaluate.py": "private-evaluator",
                               "candidate.py": "trial"})
        self.assertEqual(meta["shards"], [9, 6])
        self.assertEqual(meta["manifestSha256"], lab.digest(self.manifest))
        self.assertEqual(meta["sha256"], {k: lab.digest(v) for k,v in src.items()})

    async def test_custom_script_replay_includes_only_verified_winner(self):
        from package.plugins.research import programs
        job = self.v["judgment"]
        job["nodes"].insert(0, dict(index=0, sha=lab.digest("base")))
        job["scorecard"] = programs.card(dict(job, bounds=[0, 1]), "private-evaluator")["hash"]
        src, meta = await evidence.project_reproduction(self.ops, self.v, self.action)
        plan, files, rounds, workers = programs.parse_manifest(src["replay.json"])
        self.assertEqual((files, rounds, workers), (["baseline.py", "evaluate.py", "candidate.py"], 1, 1))
        self.assertEqual(plan["range"], [0, 1])
        self.assertEqual(meta["sha256"]["replay.json"], lab.digest(src["replay.json"]))
        for title, expected in [("主问题", "OpenEvolve · loss · v3 · 11111111"), ("已有课题", "已有课题")]:
            self.assertEqual(evidence.export_title({"branches":[{"name":title}]}, (src,meta)), expected)
        job["nodes"][0]["sha"] = lab.digest("different")
        src, _ = await evidence.project_reproduction(self.ops, self.v, self.action)
        self.assertNotIn("replay.json", src)

    def test_no_duplicate_or_out_of_bounds_comparison(self):
        from package.plugins.research import programs
        job = self.v["judgment"]
        job["nodes"].insert(0, dict(index=0, sha=lab.digest("base")))
        job["scorecard"] = programs.card(dict(job, bounds=[0, 1]), "grade")["hash"]
        for code, bounds in [("base", [0, 1]), ("try", [0, 2]), ("x" * 12001, [0, 1])]:
            src = {"baseline.py":"base", "candidate.py":code, "evaluate.py":"grade"}
            evidence._script_replay(src, job, bounds, "example")
            self.assertNotIn("replay.json", src)

    async def test_no_read_for_stale_action_and_incomplete_result(self):
        from package.plugins.research.programs import ExperimentError
        for v in [dict(self.v, id=1), dict(self.v, cut=True), dict(self.v, text="changed")]:
            with self.assertRaises(ExperimentError):
                await evidence.project_reproduction(self.ops, v, self.action)
        self.ops.session.read_file.assert_not_called()

    async def test_input_mismatch_aborts_on_first_changed_file(self):
        from package.plugins.research.programs import ExperimentError
        for count, path in enumerate(self.data, 1):
            self.data[path] += "!"
            self.ops.session.read_file.reset_mock()
            with self.assertRaisesRegex(ExperimentError, "已变化"):
                await evidence.project_reproduction(self.ops, self.v, self.action)
            self.assertEqual(self.ops.session.read_file.await_count, count)
            self.data[path] = self.data[path][:-1]

    async def test_forbidden_path_never_read(self):
        from package.plugins.research.programs import ExperimentError
        j = self.v["judgment"]
        j["sample"] = "../run.json"
        j["files"][j["sample"]] = lab.digest(self.manifest)
        self.assertIsNone(evidence.project_action(self.v))
        with self.assertRaises(ExperimentError):
            await evidence.project_reproduction(self.ops, self.v, self.action)
        self.ops.session.read_file.assert_not_called()

    def dataset(self):
        from package.plugins.research import programs, datasets
        j = self.v["judgment"]
        table = "x,y\n" + "".join(f"{i},{i*2}\n" for i in range(40))
        m = dict(mode="dataset_metric", objective="Predict y", baseline="src/base.py",
                 datasetPath="samples.csv", targetColumn="y", metric="mae", direction="minimize",
                 split=dict(rolloutShards=4, gateShards=8, testShards=2, seed=0, shardRows=2))
        self.data["work/run.json"] = json.dumps(m)
        self.data["work/samples.csv"] = table
        j.update(dataset=dict(datasets.settings(m), rows=40), metric="mae")
        j["files"].update({"work/run.json": lab.digest(self.data["work/run.json"]),
                           "samples.csv": lab.digest(table)})
        j["scorecard"] = programs.card(dict(j, bounds=[0, 1]), table)["hash"]
        return evidence.project_action(self.v)

    async def test_data_requires_distinct_explicit_approval(self):
        from package.plugins.research.programs import ExperimentError
        action = self.dataset()
        self.assertNotEqual(action, self.action)
        with self.assertRaises(ExperimentError):
            await evidence.project_reproduction(self.ops, self.v, self.action)
        self.ops.session.read_file.assert_not_called()
        self.data["work/samples.csv"] += "41,82\n"
        with self.assertRaisesRegex(ExperimentError,"数据集已变化"):
            await evidence.project_reproduction(self.ops, self.v, action)

    async def test_verified_data_supports_one_candidate_replay(self):
        from package.plugins.research import programs
        action = self.dataset()
        src, meta = await evidence.project_reproduction(self.ops, self.v, action)
        self.assertEqual(self.ops.session.read_file.await_count, 3)
        self.assertEqual(src["dataset.csv"], self.data["work/samples.csv"])
        self.assertEqual(set(src), {"baseline.py","candidate.py","dataset.csv","split.json","replay.json"})
        plan, names, rounds, workers = programs.parse_manifest(src["replay.json"])
        self.assertEqual((rounds,workers), (1,1))
        self.assertEqual(names, ["baseline.py","dataset.csv","candidate.py"])
        self.assertEqual(plan["split"], meta["dataset"]["split"])
        self.assertEqual(len(json.loads(src["split.json"])["trainRows"]), 12)
        self.assertEqual(meta["sha256"], {k:lab.digest(v) for k,v in src.items()})

    async def test_mismatched_metadata_fails_closed(self):
        from package.plugins.research.programs import ExperimentError
        action = self.dataset()
        self.v["judgment"]["dataset"]["split"]["seed"] = 42
        with self.assertRaisesRegex(ExperimentError,"分片或评分配置"):
            await evidence.project_reproduction(self.ops, self.v, action)

    async def test_retained_baseline_has_no_duplicate_comparison(self):
        action = self.dataset()
        j = self.v["judgment"]
        self.v.update(text="base",sha=lab.digest("base"))
        j.update(winner=0, nodes=[dict(index=0, sha=lab.digest("base"))])
        src, meta = await evidence.project_reproduction(self.ops, self.v, action)
        self.assertNotIn("replay.json",src)
        self.assertEqual(meta["winner"],0)

    async def test_export_fork_uses_measured_seed_not_manifest_baseline(self):
        from package.plugins.research import programs
        action = self.dataset()
        j = self.v["judgment"]
        parent = dict(sha=lab.digest("previous"), datasetSha=j["files"]["samples.csv"],
                      scorecard=j["scorecard"])
        j["baselineSource"] = parent
        j["nodes"].append(dict(index=0, sha=parent["sha"]))
        seed = dict(index=0, text="previous")
        jobs = [dict(id=j["id"], version=self.v["id"], nodes=[seed])]
        src, meta = await evidence.project_reproduction(self.ops, self.v, action, jobs)
        self.assertEqual(src["baseline.py"], "previous")
        self.assertEqual(meta["baselineSource"], parent)
        for missing in ([], [dict(jobs[0], version=5)], [dict(jobs[0], nodes=[dict(seed, text="base")])]):
            with self.assertRaisesRegex(programs.ExperimentError, "原基线"):
                await evidence.project_reproduction(self.ops, self.v, action, missing)
