import asyncio
import importlib.util
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from baoxian_api.evals.isolation import EvalIsolationConfig, IsolationError
from baoxian_api.evals.models import CaseStatus, ResourceMode
from baoxian_api.evals.report import read_cases
from baoxian_api.evals.runner import EvalRunner, default_registry
from baoxian_api.evals.suites.l3_tools import BLIND, ROUTE_A_REWRITES, SEED, _load, _mysql_publication_order, _route_a
from baoxian_api.script_bm25 import TOKENIZER_VERSION


class L3ToolsTest(unittest.TestCase):
    def test_route_a_skip_avoids_retrieval_and_missing_live_description_fails(self):
        blind = _load(BLIND)["cases"]
        pure = ["第3年保费多少？"]
        search = AsyncMock(return_value={"items": []})
        mcp = SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=[])))
        result = asyncio.run(_route_a(SimpleNamespace(mcp=mcp, compare=search), blind, pure))
        self.assertEqual([call.kwargs["body"] for call in search.await_args_list],
                         [{"query": query, "top_k": 3} for query in ROUTE_A_REWRITES.values()])
        self.assertEqual(set(result["missing_contract"]), {
            "bounds_and_skip", "keyword_rewrite", "unscoped_by_default",
        })
        self.assertFalse(result["passed"])

    def test_late_mysql_build_does_not_replace_a_published_or_archived_snapshot(self):
        seed = next(row for row in _load(SEED) if row["script_code"] == "OBJ_COMPANY_SAFETY")
        self.assertEqual(asyncio.run(_mysql_publication_order(seed, "保险公司倒闭偿付能力安全吗")),
                         {"publish": [2, 2, 2], "archive": [2, 2, 2]})

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "install the optional mcp extra")
    def test_public_runner_requires_isolation_and_executes_the_l3_matrix(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runner = EvalRunner(default_registry(), root / "reports")
            with self.assertRaisesRegex(IsolationError, "disallows resource mode"):
                runner.run(suite_ids=["l3_tools"])
            self.assertFalse((root / "reports").exists())
            isolation = EvalIsolationConfig("eval_l3", "eval-l3", "eval-l3", root / "state", "eval-l3")
            report = runner.run(suite_ids=["l3_tools"], resource_mode=ResourceMode.ISOLATED_WRITE,
                                isolation=isolation, trace=True)
            rows = read_cases(report)
            self.assertEqual({row["case_id"] for row in rows}, {
                "actuarial", "workbuddy_sdk", "materials", "scripts", "script_hot_update", "tenant_security",
            })
            self.assertEqual({row["case_id"]: row["status"] for row in rows},
                             {row["case_id"]: CaseStatus.FAILED if row["case_id"] == "scripts"
                              else CaseStatus.PASSED for row in rows}, rows)
            results = {row["case_id"]: json.loads((report / row["trace_ref"]).read_text(encoding="utf-8"))["trace"]
                       for row in rows}
            self.assertEqual(results["actuarial"]["unpublished"]["kind"], "unavailable")
            scripts = results["scripts"]
            self.assertGreaterEqual(scripts["recall_numerator"] / scripts["recall_denominator"], 0.90)
            self.assertEqual((scripts["false_retrieval_numerator"], scripts["false_retrieval_denominator"]), (0, 6))
            self.assertEqual(scripts["pure_calculation_violations"], [])
            self.assertEqual((scripts["blind_hits_at_3"], scripts["blind_positive_total"]), (21, 24))
            self.assertEqual((scripts["ood_false_positive_count"], scripts["ood_total"]), (3, 10))
            self.assertEqual(scripts["ood_false_positive_rate"], 0.30)
            self.assertFalse(scripts["raw_bm25_passed"])
            self.assertTrue(scripts["route_a_passed"], scripts["route_a"])
            route_a = scripts["route_a"]
            self.assertEqual(route_a["missing_contract"], [])
            searches = [row for row in route_a["decisions"] if row["action"] == "search"]
            self.assertEqual(len(searches), 3)
            for row in searches:
                self.assertEqual(set(row["arguments"]), {"query", "top_k"})
                self.assertTrue(row["passed"], row)
            skips = [row for row in route_a["decisions"] if row["action"] == "skip"]
            self.assertEqual(sum(row["reason"] == "out_of_scope" for row in skips), scripts["ood_total"])
            self.assertEqual(sum(row["reason"] == "pure_calculation" for row in skips),
                             scripts["pure_calculation_denominator"])
            self.assertTrue(all(row["returned"] == [] and "arguments" not in row for row in skips))
            self.assertEqual(scripts["index_version"], TOKENIZER_VERSION)
            self.assertEqual(results["workbuddy_sdk"]["gateway"], "disabled")
            self.assertEqual(results["tenant_security"]["different_subject"]["read_insurance_result"], 404)
            self.assertEqual(results["workbuddy_sdk"]["optional_tools"], 0)
            self.assertEqual(list(isolation.state_dir.iterdir()), [])
