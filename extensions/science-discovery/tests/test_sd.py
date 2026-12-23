import os, sys, unittest, zipfile, tempfile, json, types
from pathlib import Path

base = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(base))
from package.plugins.research import lab, structures


class LabTests(unittest.TestCase):
    def setUp(self):
        self.state = dict(
            mode="tree", active=0, branches=[dict(name="Q", notes=["citation 1"])]
        )

    def test_prune(self):
        s = self.state
        s["width"] = 1
        lab.save(s, "a", "- 子问题 · a\n- 子问题 · b")
        self.assertEqual(len(s["branches"]), 2)
        s["active"] = 1
        lab.fork(s, "c")
        s["branches"][1]["pruned"] = True
        self.assertEqual(lab.allowance(s), 0)
        lab.save(s, "b", "- 子问题 · x")
        self.assertEqual(len(s["branches"]), 3)
        s["branches"][1]["pruned"] = False
        self.assertEqual(lab.allowance(s), 1)

    def test_restore_and_archive(self):
        import tarfile, io, hashlib
        from package.plugins.research import evidence

        s = self.state
        lab.save(s, "orig", "初稿")
        lab.save(s, "two", "第二稿")
        self.assertTrue(lab.restore(s, 1))
        self.assertEqual(s["versions"][-1]["text"], "初稿")
        self.assertEqual(s["versions"][-1]["origin_turn"], "orig")
        s["import_status"] = "private_status"
        lab.save(s, "long", "z" * 50001)
        lab.save(s, "last", "正文")
        self.assertFalse(lab.restore(s, 4))
        with tarfile.open(fileobj=io.BytesIO(evidence.archive(s, "id"))) as tar:
            m = json.load(tar.extractfile("manifest.json"))
            # The SD importer validates any present trajectory as a structured
            # index. An evidence-only export must omit it, even for zero runs.
            records = json.load(tar.extractfile("records.json"))
            self.assertNotIn("trajectory", records["sessions"][0])
            self.assertEqual(records["sessions"][0]["runs"], [])
            for entry in m["inventory"]:
                data = tar.extractfile(entry["path"]).read()
                self.assertNotIn(b"private_status", data)
                self.assertEqual(hashlib.sha256(data).hexdigest(), entry["checksum"])
                self.assertEqual(len(data), entry["sizeBytes"])

    def test_holdout(self):
        s = self.state
        s["mode"] = "evolve"
        run = s["branches"][0]["run"] = dict(terms=["tree"], method="puct", items=[])
        self.assertFalse(lab.holdout(run, "Streetree"))
        self.assertTrue(lab.holdout(run, "secret"))
        self.assertNotIn("secret", lab.workflow(s))
        lab.candidates(run, ["secret", "tree"], None)
        self.assertFalse(lab.holdout(run, "more"))
        self.assertTrue(lab.finish(run))
        self.assertFalse(lab.finish(run))
        self.assertEqual(run["winner"], 1)
        self.assertEqual(run["items"][1]["validation"], 0)
        lab.candidates(run, ["tree secret"], None)
        self.assertEqual(len(run["items"]), 2)

    def test_graph(self):
        s = self.state
        lab.save(s, "t", "- 子问题 · First\n- 子问题 · Second\n- 子问题 · First")
        self.assertEqual(len(s["branches"]), 3)
        s["active"] = 2
        lab.fork(s, "nested")
        self.assertEqual(lab.route(s), ["Q", "Second", "nested"])
        for i in range(16):
            lab.fork(s, str(i))
        self.assertEqual(len(s["branches"]), 12)

    def test_ledger(self):
        s = self.state
        lab.save(s, "1", "draft")
        v = s["versions"][0]
        s["branches"][0]["notes"].clear()
        lab.save(s, "1", "duplicate")
        lab.save(s, "2", "revision")
        self.assertEqual(v["sources"], ["citation 1"])
        self.assertEqual(s["versions"][1]["previous"], lab.digest("draft"))
        self.assertIn("+revision", lab.diff(s["versions"], s["versions"][1]))
        for i in range(69):
            lab.save(s, "turn" + str(i), "x")
        self.assertEqual(len(s["versions"]), 64)

    def test_both_searches(self):
        for method in ("puct", "open"):
            s = self.state
            s["mode"] = "evolve"
            r = s["branches"][0]["run"] = dict(
                method=method, terms=["urban", "tree"], items=[]
            )
            lab.save(s, method, "- 候选 · urban\n- 候选 · urban tree\n- 候选 · other")
            self.assertEqual([x["score"] for x in r["items"]], [0.5, 1, 0])
            self.assertIn(lab.search(r), range(3))
            r["paused"] = True
            lab.save(s, method + "2", "- 候选 · one more")
            self.assertEqual(len(r["items"]), 3)
            lab.candidates(r, [str(i) for i in range(40)], 5)
            self.assertEqual(len(r["items"]), 32)

    def test_file_boundaries(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "shape.pdb"
            path.write_text("HEADER")
            self.assertEqual(structures.selected(d, path.name)["content"], "HEADER")
            for bad in ["../shape.pdb", "/shape.pdb", "a.txt", "C:\\shape.pdb"]:
                self.assertIsNone(structures.selected(d, bad))
            os.symlink(path, Path(d) / "link.pdb")
            self.assertIsNone(structures.selected(d, "link.pdb"))
            path.write_bytes(b"a" * 4_000_001)
            self.assertIsNone(structures.selected(d, path.name))

    def test_manifest(self):
        version = json.loads(
            (base / "package" / "manifest.json").read_text(encoding="utf-8")
        )["package"]["version"]
        with zipfile.ZipFile(base / f"ScienceDiscovery-{version}.zip") as z:
            self.assertIsNone(z.testzip())
            names = z.namelist()
            self.assertEqual(
                sum(f.endswith("/SKILL.md") and "/experts/" not in f for f in names), 17
            )
            self.assertEqual(
                sum("/experts/" in f and f.endswith("/SKILL.md") for f in names), 8
            )
            self.assertEqual(
                sum("/experts/" in f and f.endswith("/manifest.json") for f in names), 9
            )
            self.assertEqual(
                json.loads(z.read("manifest.json"))["package"]["id"],
                "science.discovery.native",
            )
            for f in names:
                self.assertNotRegex(z.read(f), rb"sk-[a-zA-Z0-9]{28,}")
                self.assertNotRegex(z.read(f), rb"/workspace/(?:scratch/|SD-|shared/)")


if __name__ == "__main__":
    unittest.main()
