import json
from pathlib import Path
import time
import unittest

from baoxian_api.script_bm25 import ScriptBM25Index, TOKENIZER_VERSION, tokenize_zh_en


SEED_PATH = Path(__file__).resolve().parents[3] / "config" / "hermes-insurance" / "scripts-seed.json"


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

        # Frozen positive eval set (24 queries covering all 6 scenarios)
        positive_cases = [
            ("这款产品整体有什么特点适合谁买", None, "INTRO_PRODUCT_OVERVIEW"),
            ("主险和附加险有什么区别怎么搭配", None, "INTRO_MAIN_AND_RIDER"),
            ("这个产品现在是在售还是停售了", None, "INTRO_SALE_STATUS"),
            ("年金险和增额终身寿的核心定位区别", None, "INTRO_SAVINGS_POSITIONING"),
            ("30岁交10年演示利益应该怎么看懂", "quote_illustration", "ILLUST_HOW_TO_READ"),
            ("现金价值已交保费和基本保额有什么区别", "quote_illustration", "ILLUST_KEY_TERMS"),
            ("什么时候能回本现价超过已交保费", "quote_illustration", "ILLUST_BREAKEVEN_NODE"),
            ("缴费期选3年5年还是10年怎么权衡", "quote_illustration", "ILLUST_PAYMENT_TERM"),
            ("这家公司分红实现率靠谱吗怎么看历史数据", "dividend_solvency", "DIV_REALIZATION_GUIDE"),
            ("保险公司偿付能力充足率和风险综合评级怎么看", "dividend_solvency", "DIV_SOLVENCY_GUIDE"),
            ("增额红利和现金红利有什么区别", "dividend_solvency", "DIV_BONUS_TYPE"),
            ("分红演示的中档和高档利益能保证拿到吗", "dividend_solvency", "DIV_NON_GUARANTEED"),
            ("两款保险产品怎么客观对比哪个更划算", "product_comparison", "COMP_FRAMEWORK"),
            ("对比两款产品时其中一个缺数据怎么办", "product_comparison", "COMP_MISSING_DATA"),
            ("不同投保条件比如年龄交费期不一样能直接比吗", "product_comparison", "COMP_SAME_CONDITION"),
            ("分红险和传统固定增额险怎么选对比", "product_comparison", "COMP_DIVIDEND_VS_FIXED"),
            ("前期退保亏太多钱流动性太差了怎么办", "objection_handling", "OBJ_EARLY_SURRENDER"),
            ("怕保险公司倒闭钱拿不回来安全吗", "objection_handling", "OBJ_COMPANY_SAFETY"),
            ("收益率不如银行存款或者理财值得买吗", "objection_handling", "OBJ_VS_DEPOSIT"),
            ("客户担心分红实现率波动达不到演示怎么办", "objection_handling", "OBJ_DIVIDEND_FLUCTUATION"),
            ("条款里什么情况不赔免责条款怎么看", "clause_qa", "CLAUSE_EXCLUSION"),
            ("等待期多久等待期内出险怎么处理", "clause_qa", "CLAUSE_WAITING_PERIOD"),
            ("身故保险金和满期金怎么领取需要什么材料", "clause_qa", "CLAUSE_BENEFIT_CLAIM"),
            ("犹豫期退保和正常退保有什么区别", "clause_qa", "CLAUSE_COOLING_OFF"),
        ]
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
        negative_cases = [
            "你好请问今天北京天气如何",
            "帮我写一段Python快速排序代码",
            "周末去哪里旅游比较好玩",
            "请把这段英文翻译成中文",
            "谢谢你再见",
            "中午吃什么菜比较健康",
        ]
        for query in negative_cases:
            self.assertEqual(index.search(query, top_k=3), [], f"False positive for negative query: {query}")

        # Pure numeric calculation queries without expression/objection intent should return empty
        pure_calc_cases = [
            "男0岁趸交2000第5年现价是多少",
            "35岁女10年交每年5万基本保额多少",
            "查一下第20年末退保金数字",
            "算下40岁男5年交年交1万保费",
        ]
        for query in pure_calc_cases:
            self.assertEqual(index.search(query, top_k=3), [], f"Pure calc should not trigger script: {query}")


if __name__ == "__main__":
    unittest.main()
