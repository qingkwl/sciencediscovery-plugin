"""Declare-closure coverage for source_claims (PLG-EVOLVE-MEM-01).

Named cases mirror upstream test/memory-declare-real.spec.ts's flow —
query_graph picks a file, declare_claim attaches the citation, declare_artifact
freezes the snapshot, then report references resolve — plus the vendored
memory-graph arXiv normalization (#2406) and the 422-style error codes.
"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from package.plugins.research import agent_tools as tools, extension


class DeclareClosure(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.host = extension.Research()
        self.snap = NS(exists=False, version=0)

        async def save(ref, value, expected_version):
            self.assertEqual(self.snap.version, expected_version)
            self.snap.value = value
            self.snap.exists = True
            self.snap.version += 1

        self.ops = NS(
            session_context=NS(session_id="test", metadata={}),
            state=NS(set=save, get=AsyncMock(return_value=self.snap)),
            tool=NS(register=AsyncMock()),
        )
        self.turn = dict(user_query="生成统计报告", request_id="req")
        self.host.inflight[self.host.sid(self.ops)] = self.turn
        self.ops.tool.check = AsyncMock(return_value=NS(decision="allow"))
        body = "Salinity rose [sourcefile1]."
        self.ops.session = NS(read_file=AsyncMock(return_value={
            "status": "ready",
            "file": {"content": body, "size": len(body.encode()), "mimeType": "text/markdown"},
        }))

    async def call(self, name, **kw):
        return await tools.invoke(self.host, self.ops, name, kw)

    # --- The happy path, pinned end to end (upstream memory-declare-real). ---

    async def test_query_pick_declare_and_report_resolves(self):
        """query_graph → declare_claim → declare_artifact → reader resolves."""
        from package.plugins.research import memory, report_refs

        self.turn.update(trace=[dict(name="run_shell", id="c1", sha="a")])
        with patch("package.plugins.research.source_claims.uploads",
                   AsyncMock(return_value={"id1": "/assets/a.csv"})):
            result = await self.call("query_graph", query="a.csv")
            self.assertEqual(result["hits"][0]["extra"]["file_id"], "id1")

            self.ops.tool.call = AsyncMock(return_value=NS(result=NS(success=True, data=dict(
                file_path="/assets/a.csv", start_line=1, end_line=2, line_count=2,
                content="     1\tindex,value\n     2\t1,2"))))

            claim = await self.call(
                "declare_claim", content="Salinity rose",
                cites_source_file_aliases={"sourcefile1": "id1"},
            )
            self.assertEqual(claim["status"], "pending_artifact")
            self.assertEqual(claim["claim_id"], "claim-1")

        # The report body must cite [sourcefile1] for attach() to freeze it.
        receipt = await tools.invoke(self.host, self.ops, "declare_artifact",
                                     dict(path="outputs/analysis.md", name="analysis.md"))
        self.assertIn("version_id", receipt)
        state = self.snap.value
        source, report = state["versions"]
        self.assertEqual(source["upload_id"], "id1")
        ref, = report_refs.packet(state, report)["references"]
        self.assertEqual(ref["label"], "sourcefile1")
        self.assertEqual(ref["text"], "index,value\n1,2")
        self.assertIn(["v2", "v1", "引用文件"], memory.project(state)["edges"])

    # --- 422-style error codes (source_claims.invoke contract). ---

    async def test_error_expected_text_file_claim(self):
        for bad in (
            dict(content="", cites_source_file_aliases={"sourcefile1": "id1"}),
            dict(content="x" * 2001, cites_source_file_aliases={"sourcefile1": "id1"}),
            dict(content="ok"),
            dict(content="ok", cites_source_file_aliases={"sourcefile1": "id1"},
                 cites_evidence_aliases={"evidence1": "x"}),
        ):
            with patch("package.plugins.research.source_claims.uploads",
                       AsyncMock(return_value={"id1": "/assets/a.csv"})):
                self.assertEqual((await self.call("declare_claim", **bad))["error"],
                                 "expected_text_file_claim", bad)

    async def test_error_unknown_source_file_without_query_first(self):
        with patch("package.plugins.research.source_claims.uploads",
                   AsyncMock(return_value={"id1": "/assets/a.csv"})):
            result = await self.call(
                "declare_claim", content="Claim text",
                cites_source_file_aliases={"sourcefile1": "idX"},
            )
            self.assertEqual(result["error"], "unknown_source_file")

    async def test_error_claim_scope_or_limit(self):
        self.turn["file_claims"] = dict(scope=("other", "req", 0), files={}, claims=[])
        with patch("package.plugins.research.source_claims.uploads",
                   AsyncMock(return_value={"id1": "/assets/a.csv"})):
            self.assertEqual((await self.call(
                "declare_claim", content="Claim",
                cites_source_file_aliases={"sourcefile1": "id1"}))["error"],
                "claim_scope_or_limit")

    async def test_error_source_limit_after_three_files(self):
        # Three snapshots are already pending; a fourth distinct file must
        # hit the source_limit guard before any host read.
        sid = self.host.sid(self.ops)
        scope = (sid, "req", 0)
        files = {"a": "/x/a.csv", "b": "/x/b.csv", "c": "/x/c.csv", "d": "/x/d.csv"}
        for key in files:
            self.turn.setdefault("graph_uploads", {})[key] = (scope, files[key])
        self.turn["file_claims"] = dict(scope=scope, files={
            "sourcefile1": dict(key="a", name="a.csv", text="one\ntwo"),
            "sourcefile2": dict(key="b", name="b.csv", text="one\ntwo"),
            "sourcefile3": dict(key="c", name="c.csv", text="one\ntwo"),
        }, claims=[])
        self.ops.tool.call = AsyncMock()
        with patch("package.plugins.research.source_claims.uploads",
                   AsyncMock(return_value=files)):
            result = await self.call(
                "declare_claim", content="Claim",
                cites_source_file_aliases={"sourcefile4": "d"},
            )
            self.assertEqual(result["error"], "source_limit")
            self.ops.tool.call.assert_not_awaited()

    async def test_error_graph_disabled(self):
        # source_claims.invoke consults recovery.get twice: first for the
        # study_graph preference (application scope), then for STATE (session
        # scope). Route by the ref's key to keep both lookups consistent.
        async def fake_get(ops, ref):
            key = getattr(ref, "key", "")
            if "study_graph" in str(key):
                return NS(exists=True, version=0, value={"disabled": True})
            return NS(exists=False, version=0, value=None)

        state = {"branches": [], "versions": [], "active": 0, "memory_center": "b0"}
        with patch("package.plugins.research.source_claims.recovery.get", fake_get), \
             patch("package.plugins.research.extension.unpack", return_value=state), \
             patch("package.plugins.research.source_claims.uploads",
                   AsyncMock(return_value={})):
            self.assertEqual((await self.call("query_graph", query="anything")),
                             dict(error="graph_disabled"))

    async def test_error_inactive_tool_context(self):
        # A turn that is no longer the in-flight one (the request rotated
        # while the tool call was in flight) must not query or declare.
        self.turn["user_query"] = None
        self.assertEqual((await self.call("query_graph", query="x")),
                         dict(error="inactive_tool_context"))

    async def test_error_invalid_query(self):
        state = {"branches": [], "versions": [], "active": 0, "memory_center": "b0"}
        with patch("package.plugins.research.source_claims.uploads", AsyncMock(return_value={})), \
             patch("package.plugins.research.extension.unpack", return_value=state):
            self.assertEqual((await self.call("query_graph", query=""))["error"], "invalid_query")
            self.assertEqual((await self.call("query_graph", query="x" * 513))["error"], "invalid_query")


class ArxivNormalization(unittest.TestCase):
    """Upstream #2406: every spelling of one paper canonicalizes to one node."""

    def setUp(self):
        # The vendored persistence resolves external URL templates through
        # SCIENCE_AGENT_EXTERNAL_URLS_PATH (or config/external-urls.json next
        # to a parent). The plugin ships the same file under literature/.
        config = Path(__file__).resolve().parents[1] / \
            "package/plugins/research/literature/config/external-urls.json"
        self._env = patch.dict("os.environ",
                               {"SCIENCE_AGENT_EXTERNAL_URLS_PATH": str(config)})
        self._env.start()
        from package.plugins.research.sciencediscovery_memory_graph import (
            external_urls,
            persistence as persistence_mod,
        )
        # _load_config is lru_cached on first use per process; clear our own
        # view so the patched path takes effect deterministically.
        external_urls._load_config.cache_clear()
        self.persistence = persistence_mod

    def tearDown(self):
        self._env.stop()
        from package.plugins.research.sciencediscovery_memory_graph import external_urls
        external_urls._load_config.cache_clear()

    def _norm(self, link):
        return self.persistence._normalize_link(link)

    def test_paper_spellings_merge(self):
        ids = ["https://arxiv.org/abs/2401.12345",
               "https://arxiv.org/abs/2401.12345v2",
               "arxiv:2401.12345",
               "arXiv:2401.12345v3",
               "2401.12345",
               "http://export.arxiv.org/abs/2401.12345"]
        keys = {self._norm(x) for x in ids}
        self.assertEqual(len(keys), 1, ids)

    def test_old_style_identifier_merges(self):
        a = self._norm("https://arxiv.org/abs/math.NA/0601234")
        b = self._norm("arXiv:math.NA/0601234")
        self.assertEqual(a, b)
        self.assertIn("0601234", a)

    def test_html_and_pdf_pages_stay_webpages(self):
        html = self._norm("https://arxiv.org/html/2401.12345v1")
        pdf = self._norm("https://arxiv.org/pdf/2401.12345")
        abs_url = self._norm("https://arxiv.org/abs/2401.12345")
        self.assertNotEqual(html, abs_url)
        self.assertNotEqual(pdf, abs_url)
        self.assertEqual(self.persistence.arxiv_page_id(html),
                         self.persistence.arxiv_page_id(pdf))
        self.assertEqual(self.persistence.arxiv_page_id(pdf), "2401.12345")

    def test_arxiv_page_id_takes_bare_ids_and_prefix(self):
        self.assertEqual(self.persistence.arxiv_paper_id("2401.12345v2"), "2401.12345")
        self.assertIsNone(self.persistence.arxiv_paper_id("https://arxiv.org/html/2401.12345"))
        self.assertEqual(self.persistence.arxiv_page_id("https://arxiv.org/html/2401.12345v1"),
                         "2401.12345")

    def test_non_arxiv_links_untouched(self):
        self.assertEqual(self._norm("https://example.com/paper"),
                         "https://example.com/paper")


if __name__ == "__main__":
    unittest.main()
