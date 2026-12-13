"""Contract tests for the live and saved illustration paths. No network or database."""
import unittest
from unittest.mock import patch
import live
from dividend_methods import describe


class TestRouting(unittest.TestCase):
    def route(self, pid, method, options, selected=None, factor=100):
        data={'dividend_scenario_id':selected}
        with patch.object(live,'options',return_value=dict(dividendPolicy=describe(pid),
            dividends=[dict(id=k,method=v) for k,v in options.items()])):
            live._reference(pid,data,method,factor)
        return data['dividend_scenario_id']

    def test_cash_distribution_with_purchase_only(self):
        self.assertEqual(describe(264)['distribution'],'现金红利')
        self.assertEqual(self.route(264,'paid_up',{'direct':'addition'}),'direct')
        with self.assertRaises(ValueError):
            self.route(264,'cash',{'direct':'addition'})

    def test_payment_offset_uses_cash_reference(self):
        options={'first':'addition','second':'accumulate'}
        self.assertEqual(self.route(214,'offset',options,'first'),'second')
        self.assertEqual(self.route(214,'paid_up',options,'second'),'first')

    def test_paid_up_uses_the_registered_cash_reference_for_every_factor(self):
        options={'cash-source':'cash','purchased':'paid_up'}
        self.assertEqual(self.route(363,'paid_up',options,'purchased'),'cash-source')
        # The public trial defaults an omitted factor to 100. A purchase is derived
        # from the registered cash reference at both boundaries as well.
        for factor in (0,200):
            self.assertEqual(self.route(363,'paid_up',options,'purchased',factor),'cash-source')
        with self.assertRaises(ValueError):
            self.route(363,'paid_up',options,'other-product')

    def test_single_basis_keeps_original(self):
        seg=dict(conditions={},measure=dict(denominator='annual_premium',basis=1000))
        source=dict(product_id=317,rates=[],cash_values=[dict(result=dict(segments=[seg]))])
        trial=live.single_view(source)['cash_values'][0]['result']['segments'][0]
        self.assertEqual(trial['measure']['denominator'],'single_premium')
        self.assertEqual(trial['conditions']['payment_mode'],'single')
        self.assertEqual(seg['measure']['denominator'],'annual_premium')
        self.assertEqual(seg['conditions'],{})
