import asyncio
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

from baoxian_api.evals.isolation import EvalIsolationConfig, IsolationError
from baoxian_api.evals.models import CaseStatus, ResourceMode
from baoxian_api.evals.report import read_cases
from baoxian_api.evals.runner import EvalRunner, default_registry
from baoxian_api.evals.suites.l3_tools import SEED, _load, _mysql_publication_order
from baoxian_api.script_bm25 import TOKENIZER_VERSION


class L3ToolsTest(unittest.TestCase):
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
            self.assertEqual({row["status"] for row in rows}, {CaseStatus.PASSED}, rows)
            results = {row["case_id"]: json.loads((report / row["trace_ref"]).read_text(encoding="utf-8"))["trace"]
                       for row in rows}
            self.assertEqual(results["actuarial"]["unpublished"]["kind"], "unavailable")
            scripts = results["scripts"]
            self.assertGreaterEqual(scripts["recall_numerator"] / scripts["recall_denominator"], 0.90)
            self.assertEqual((scripts["false_retrieval_numerator"], scripts["false_retrieval_denominator"]), (0, 6))
            self.assertEqual(scripts["pure_calculation_violations"], [])
            self.assertEqual(scripts["index_version"], TOKENIZER_VERSION)
            self.assertEqual(results["workbuddy_sdk"]["gateway"], "disabled")
            self.assertEqual(results["tenant_security"]["different_subject"]["get_crawl_task"], 404)
            self.assertEqual(list(isolation.state_dir.iterdir()), [])
