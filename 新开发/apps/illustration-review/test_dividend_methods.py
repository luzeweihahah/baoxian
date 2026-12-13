import copy
from decimal import Decimal as D
import json
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import Mock, patch

import dividend_methods as dm


def trial(pid, method, amounts, rate=None, pay=3, prices=None, single=False):
    src, key, balance = dm._FLOW.get(pid,("accumulate","c10","c12"))
    cols = [dict(column_key="year",label="年度",category="axis"),
            dict(column_key="basic",label="身故保险金",category="guaranteed"),
            dict(column_key=key,label="红利原案",category="non_guaranteed"),
            dict(column_key="obsolete",label="原案合计",category="total")]
    rows, raw = [], []
    for i,v in enumerate(amounts,1):
        rows.append(dict(year=i,cells=[dict(value=i,gap=False),dict(amount="800",gap=False),
                    dict(amount=str(v),gap=False),dict(amount="9999",gap=False)]))
        facts = {"new_addition" if src=="paid_up" else "annual_cash_dividend":dict(amount=str(v))}
        raw.append(dict(policy_year=i,fixed_cash=facts))
    case = dict(tables=[dict(title="原案",columns=cols,rows=rows,missing=0)])
    data = SimpleNamespace(age=30,payment_years=pay,is_single=single,annual_premium=100,scenario_axes={})
    before = copy.deepcopy(raw)
    lookup = Mock(return_value=prices or {})
    with patch.dict(sys.modules,dividend_prices=SimpleNamespace(prices=lookup)):
        dm.apply(pid,case,data,{},dict(rows=raw),{},100,method,rate)
    assert raw==before and lookup.call_count<=1
    t = case["tables"][0]
    return case,[dict(zip([c["column_key"] for c in t["columns"]],row["cells"])) for row in t["rows"]]


class TestDividendMethods(unittest.TestCase):
    def test_unpriced_final_year_with_zero_cash_value(self):
        data = SimpleNamespace(age=40,scenario_axes={"annuity_start_age":60,"annuity_frequency":"annual"})
        cells,total=dm._paid_up(360,data,66,5,D("1000"),D("24"),{"cash_value":{66:D(0)}})
        self.assertIsNone(total)
        self.assertEqual([c["gap"] for c in cells],[True,True,False,False,True])

    def test_native_price_roles(self):
        from dividend_prices import prices
        lookup=Mock(return_value=({1:{"amount":"9169"}},True))
        native=SimpleNamespace(_cells=lookup,_value=lambda cells,y,name:(D(cells[y]["amount"]),{}))
        measure=dict(basis=10000,quantity="single_premium",denominator="sum_assured",unit="CNY")
        segment=dict(id="net_premium",measure=measure,conditions={"rate_role":"paid_up_purchase_net"})
        snapshot={"rates":[dict(source=dict(product_id=411),result={"segments":[segment]})]}
        with patch.dict(sys.modules,{"baoxian_api.fixed_cash_dividend":native}):
            data=SimpleNamespace(is_single=True)
            self.assertEqual(prices(411,snapshot,data)["purchase"][1],D(".9169"))
            segment["conditions"]["rate_role"]="base"
            self.assertNotIn("purchase",prices(411,snapshot,data))
            role=dict(measure=dict(measure,quantity="paid_up_net_premium",denominator="paid_up_addition"),
                      conditions=dict(payment_mode="annual"),segment="addition-annual")
            snap={"edition":"A","fixed_cash_profiles":[dict(product_id=363,edition="A",purchase=role)]}
            self.assertEqual(prices(363,snap,data)["purchase"][1],D(".9169"))
            self.assertEqual(lookup.call_args.args[-1]["segment"],"addition-single")
            self.assertEqual(role["segment"],"addition-annual")
            snap["edition"]="B"
            self.assertNotIn("purchase",prices(363,snap,data))

    def test_scope(self):
        self.assertEqual(len(dm._DESC),16)
        self.assertIsNone(dm.describe(112))
        self.assertEqual([p for p in dm._DESC if dm.describe(p)["distribution"]=="增额红利"],[20])
        for p in dm._DESC:
            out = dm.describe(p)
            self.assertIn(out["default"],[x["id"] for x in out["methods"]])
        self.assertEqual(dm.describe(23)["default"],"accumulate")
        self.assertEqual(dm.describe(265)["default"],"paid_up")

    def test_quotes_in_brochure(self):
        path = Path(__file__).resolve().parents[2]/".runtime/illustration-review/terms-research.json"
        if not path.exists():
            self.skipTest("本地未提供说明书文本快照")
        texts = json.loads(path.read_text(encoding="utf-8-sig"))
        for p in dm._DESC:
            spec = dm.describe(p)
            for part in [spec,*spec["methods"]]:
                self.assertIn(part["quote"],texts[str(spec["documentId"])][part["page"]-1],p)
            if spec.get("defaultQuote"):
                self.assertIn(spec["defaultQuote"],texts[str(spec["documentId"])][spec["defaultPage"]-1],p)

    def test_offset_next_period_surplus_and_switch(self):
        case,rows = trial(215,"offset",[140,80,10,5])
        self.assertEqual([D(x["net_premium"]["amount"]) for x in rows],[100,0,0,0])
        self.assertEqual([D(x["offset_pending"]["amount"]) for x in rows],[140,120,0,0])
        self.assertEqual([D(x["cash_balance"]["amount"]) for x in rows],[0,0,30,D("35.53")])
        self.assertNotIn("obsolete",rows[0])
        self.assertEqual(rows[0]["basic"]["amount"],"800")
        self.assertEqual(case["publication_status"],"estimated")

    def test_accumulation_mode_and_rate_provenance(self):
        for pid,mode in [(17,"assumption"),(164,"implied"),(23,"disclosed"),(364,"disclosed")]:
            item=next(m for m in dm.describe(pid)["methods"] if m["id"]=="accumulate")
            self.assertEqual(item["rateMode"],mode)
            if mode=="disclosed":self.assertEqual(item["rate"],1.75)

    def test_fixed_balance_reprices_totals_without_removing_columns(self):
        keys=["survival_total_g","survival_total_d","annual_cash_d","accumulated_cash_d"]
        table=dict(columns=[dict(column_key=k,category="guaranteed" if j==0 else "non_guaranteed")
                            for j,k in enumerate(keys)],
                   rows=[dict(year=y,cells=[dict(amount=str(v),gap=False) for v in (120,9999,100,8888)]) for y in (1,2)])
        case=dict(tables=[table],curve={"factor":100})
        dm.apply(215,case,SimpleNamespace(is_single=True),{},dict(rows=[]),{},100,"accumulate",None)
        result=case["tables"][0]
        self.assertEqual([c["column_key"] for c in result["columns"]],keys)
        self.assertEqual([D(c["amount"]) for c in result["rows"][1]["cells"]],[120,322,100,202])
        self.assertEqual(D(result["rows"][1]["cells"][3]["calculated_amount"]),D("201.75"))
        with self.assertRaises(ValueError):
            dm.apply(215,case,SimpleNamespace(is_single=True),{},dict(rows=[]),{},100,"accumulate",2)

    def test_brochure_rate_has_priority_over_fitted_interval(self):
        cols=[dict(column_key=k,category='non_guaranteed') for k in ('annual_cash_d','accumulated_cash_d')]
        rows=[dict(year=n,cells=[dict(amount='50'),dict(amount=v,status=s)])
              for n,v,s in [(1,'50','original'),(2,'111','estimated'),(3,'151','original')]]
        case=dict(curve={'impliedRates':{'2':'0.22'}},tables=[dict(columns=cols,rows=rows)])
        dm.apply(23,case,SimpleNamespace(is_single=True),{},dict(rows=[]),{},100,'accumulate',None)
        self.assertEqual(rows[1]['cells'][1]['calculated_amount'],'100.8750')
        self.assertEqual(rows[2]['cells'][1]['amount'],'151')
        self.assertNotIn('impliedRates',case['curve'])

    def test_disclosed_and_override(self):
        _,rows=trial(364,"offset",[1,10,1],pay=2)
        self.assertEqual(rows[-1]["cash_balance"]["calculated_amount"],"11.1750")
        with self.assertRaises(ValueError):
            trial(364,"accumulate",[100,25],rate=0)
        _,rows=trial(360,"accumulate",[100,25],rate=0)
        self.assertEqual(rows[-1]["cash_balance"]["amount"],"125.00")

    def test_unknown_rate_uses_first_preset_by_default(self):
        case,rows=trial(360,"accumulate",[10,15])
        self.assertFalse(rows[0]["cash_balance"]["gap"])
        self.assertEqual(rows[1]["cash_balance"]["amount"],"25.18")
        self.assertEqual(case["dividendMethod"]["rateMode"],"assumption")
        self.assertEqual(case["publication_status"],"estimated")

    def test_convert_one_year_at_a_time(self):
        _,rows=trial(17,"cash",[100,120],prices={"purchase":{1:D(".5"),2:D(".75")}})
        self.assertEqual(rows[1]["method_annual"]["amount"],"90.00")
        self.assertEqual(rows[1]["cash_received"]["amount"],"140.00")
        _,rows=trial(411,"accumulate",[100,120],rate=2,prices={"purchase":{1:D(".5"),2:D(".75")}})
        self.assertEqual(rows[1]["cash_balance"]["amount"],"141.00")

    def test_no_rate_reversal(self):
        _,rows=trial(17,"cash",[100,120],prices={"purchase":{2:D(".75")}})
        self.assertIn("净费率",rows[0]["method_annual"]["reason"])
        self.assertTrue(rows[1]["cash_received"]["gap"])
        self.assertFalse(rows[1]["method_annual"]["gap"])

    def test_363_anniversary_before_switch(self):
        prices={"purchase":dict.fromkeys(range(1,5),D("1")),"cash_value":dict.fromkeys(range(1,5),D(".5"))}
        case,rows=trial(363,"paid_up",[100,100,100,100],pay=3,prices=prices)
        self.assertEqual(rows[2]["paid_death"]["amount"],"150.00")
        self.assertEqual(rows[3]["paid_death"]["calculated_amount"],str(D("400")*D("1.0175")**3))
        self.assertTrue(any("说明书954第4页" in x["text"] for x in case["tables"][0]["footnote_text"]))
        minor=SimpleNamespace(age=14)
        cells,_=dm._paid_up(363,minor,4,3,D("300"),D("100"),prices)
        self.assertEqual(cells[-1]["amount"],"200.00")

    def test_paid_purchase(self):
        prices={"purchase":{1:D(".5"),2:D(".25")},"cash_value":{1:D(".3"),2:D(".4")}}
        _,rows=trial(363,"paid_up",[100,150],prices=prices)
        self.assertEqual(rows[1]["paid_balance"]["amount"],"800.00")
        self.assertEqual(rows[1]["paid_cv"]["amount"],"320.00")
        self.assertEqual(rows[1]["paid_death"]["amount"],"320.00")

    def test_unchanged_disclosure(self):
        case,rows=trial(20,"addition",[5,6])
        self.assertEqual(case["tables"][0]["title"],"原案")
        self.assertEqual(rows[1]["annual_addition_d"]["amount"],"6")
        case,rows=trial(214,"accumulate",[12,15])
        self.assertEqual(rows[1]["c10"]["amount"],"15")

    def test_storage_and_offset_are_distinct(self):
        _,rows=trial(16,"offset",[100,200,300,400],pay=2)
        self.assertEqual(rows[3]["cash_balance"]["amount"],"900.00")
        self.assertNotIn('accumulate',[m['id'] for m in dm.describe(16)['methods']])
        with self.assertRaises(ValueError):
            trial(16,"accumulate",[100,200,300,400],rate=1)
        with self.assertRaises(ValueError):
            trial(16,"offset",[100,200],rate=1)

    def test_annuity_timing_and_zero_purchase(self):
        data = SimpleNamespace(age=40,scenario_axes={"annuity_start_age":60,"annuity_frequency":"annual"})
        prices = {"purchase":{20:D(".4"),30:D(".4")},"cash_value":{20:D(".5"),30:D(".3")}}
        cells,total = dm._paid_up(360,data,20,5,D(0),D(20),prices)
        self.assertEqual(cells[-1]["amount"],"50.00")
        cells,total = dm._paid_up(360,data,30,5,total,D(20),prices)
        self.assertEqual(cells[-1]["amount"],"120.00")
        _,rows = trial(360,"paid_up",[0,0],prices={})
        self.assertEqual(rows[1]["paid_cv"]["amount"],"0.00")

    def test_missing_year_does_not_invent_history(self):
        case = {"tables":[{"columns":[{"column_key":"c05","category":"non_guaranteed"}],
                    "rows":[{"year":y,"cells":[{"amount":"100"}]} for y in [1,3]]}]}
        data = SimpleNamespace(is_single=False,payment_years=2)
        dm.apply(360,case,data,{},{"rows":[]},{},100,"accumulate",2)
        self.assertTrue(case["tables"][0]["rows"][1]["cells"][-1]["gap"])

    def test_reject_incompatible_choice(self):
        for pid,method,rate in [(20,"cash",None),(23,"cash",None),(215,"accumulate","NaN"),
                               (17,"accumulate",-1),(415,"cash",2),(264,"addition",None)]:
            with self.assertRaises(ValueError):
                trial(pid,method,[5],rate=rate)
        with self.assertRaises(ValueError):
            trial(360,"offset",[5],single=True)
        with self.assertRaises(ValueError):
            trial(215,"offset",[5],pay=1)


if __name__=="__main__":
    unittest.main()

