import json
from pathlib import Path
import time
import unittest

from baoxian_api.script_bm25 import ScriptBM25Index, TOKENIZER_VERSION, tokenize_zh_en


SEED_PATH = Path(__file__).resolve().parents[3] / "config" / "hermes-insurance" / "scripts-seed.json"

FROZEN_PATH = Path(__file__).resolve().parent / "fixtures" / "evals" / "l3_tools" / "scripts-frozen-v1.json"


class ScriptBM25Tests(unittest.TestCase):
    def test_tokenizer_normalizes_unicode_and_keeps_alnum_and_zh_bigrams(self):
        tokens = tokenize_zh_en("ＡＩＡ分红实现率2025年IRR对比")
        self.assertIn("aia", tokens)
        self.assertIn("2025", tokens)
        self.assertIn("irr", tokens)
        self.assertIn("分红", tokens)
        self.assertIn("实现", tokens)
        self.assertIn("现率", tokens)
        self.assertTrue(TOKENIZER_VERSION)

    def test_zero_match_excluded_and_category_fallback(self):
        docs = [
            {
                "script_code": "OBJ_DIVIDEND_FLUCTUATION",
                "version": 1,
                "scenario": "objection_handling",
                "product_category": "dividend_annuity",
                "title": "分红实现率波动与不确定性顾虑应答",
                "keywords": ["分红", "实现率", "波动", "靠谱", "不确定"],
                "summary": "解释保证与非保证结构，引用历史实现率口径",
                "response_structure": ["共情顾虑", "拆解保证加分红结构", "引用历史实现率", "提示风险"],
                "script_template": "理解您对{{product_name}}分红波动的顾虑。",
                "slots": ["product_name"],
                "compliance_warnings": ["历史实现率不代表未来表现"],
            },
            {
                "script_code": "OBJ_COMPANY_SAFETY",
                "version": 1,
                "scenario": "objection_handling",
                "product_category": "general",
                "title": "担心保险公司倒闭与偿付能力安全应答",
                "keywords": ["倒闭", "安全", "偿付能力", "监管", "保险公司"],
                "summary": "说明监管机制与偿付能力充足率指标",
                "response_structure": ["认可关切", "说明监管与偿付指标", "引用最新季报", "总结"],
                "script_template": "关于{{company_name}}稳健性，可查看{{report_period}}偿付能力。",
                "slots": ["company_name", "report_period"],
                "compliance_warnings": ["须注明偿付能力披露期次"],
            },
        ]
        index = ScriptBM25Index(docs, min_score=1.2)
        # Zero match returns empty
        self.assertEqual(index.search("今天天气怎么样适合出去玩吗"), [])
        # Specific category matches both specific and general fallback
        res = index.search("保险公司会倒闭吗偿付能力安全吗", product_category="dividend_annuity", top_k=3)
        self.assertEqual([r["script_code"] for r in res], ["OBJ_COMPANY_SAFETY"])
        # Category filter excludes unrelated specific category when searching a different category
        res2 = index.search("分红实现率波动靠谱吗", product_category="medical", top_k=3)
        self.assertEqual(res2, [])

    def test_seed_corpus_frozen_eval_recall_negative_and_pure_calc_rejection(self):
        seed_items = json.loads(SEED_PATH.read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(seed_items), 20)
        index = ScriptBM25Index(seed_items, min_score=1.5)

        frozen = json.loads(FROZEN_PATH.read_text(encoding="utf-8"))

        # Frozen positive eval set (24 queries covering all 6 scenarios)
        positive_cases = frozen["positive_cases"]
        hits = 0
        t0 = time.perf_counter()
        for query, scenario, expected_code in positive_cases:
            results = index.search(query, scenario=scenario, top_k=3)
            codes = [item["script_code"] for item in results]
            if expected_code in codes:
                hits += 1
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        recall_at_3 = hits / len(positive_cases)
        self.assertGreaterEqual(recall_at_3, 0.90, f"Recall@3 too low: {hits}/{len(positive_cases)}")
        self.assertLess(elapsed_ms / len(positive_cases), 15.0)

        # Negative / chitchat cases should return empty
        negative_cases = frozen["negative_cases"]
        for query in negative_cases:
            self.assertEqual(index.search(query, top_k=3), [], f"False positive for negative query: {query}")

        # Pure numeric calculation queries without expression/objection intent should return empty
        pure_calc_cases = frozen["pure_calc_cases"]
        for query in pure_calc_cases:
            self.assertEqual(index.search(query, top_k=3), [], f"Pure calc should not trigger script: {query}")


if __name__ == "__main__":
    unittest.main()
