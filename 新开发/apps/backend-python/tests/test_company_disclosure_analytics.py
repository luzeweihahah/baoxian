import unittest
from types import SimpleNamespace


def report(period, version, *, company_id=1, date='2026-10-30', value='125.20', unit='人民币万元'):
    original = {'url': f'https://example.org/{period}/{version}.pdf', 'sha256': version, 'path': f's/{version}.pdf'}
    evidence = {**original, 'reportPeriod': period, 'page': 2, 'row': '原表', 'column': '本季度数'}
    return {
        'companyId': company_id, 'candidate': {'kind': 'solvency', 'reportPeriod': period, 'version': version,
                                               'disclosedOn': date}, 'status': 'acquired', 'issues': [],
        'original': original, 'resultPath': f'a/{period}-{version}.json', 'capturedAt': date,
        'facts': {
            'coreSolvencyRatio': {'period': period, 'value': value, 'rawValue': value + '%',
                                  'unit': '%', 'evidence': evidence},
            'comprehensiveSolvencyRatio': {'period': period, 'value': '170', 'rawValue': '170%',
                                           'unit': '%', 'evidence': evidence},
            'netProfit': [{'period': period, 'basis': 'quarter', 'value': '-5', 'rawValue': '-5',
                           'unit': unit, 'evidence': evidence},
                          {'period': period, 'basis': 'year_to_date', 'value': '25', 'rawValue': '25',
                           'unit': unit, 'evidence': evidence}],
            'totalAssets': [{'period': period, 'basis': 'period_end', 'value': '9000', 'rawValue': '9,000',
                             'unit': unit, 'evidence': evidence}],
            'riskRatings': [{'period': '2026-Q2', 'value': 'AAA', 'unit': '级', 'evidence': evidence}],
        },
    }


class QuarterlyDisclosuresTest(unittest.TestCase):
    def test_quarters_keep_gaps_current_and_superseded_facts(self):
        from baoxian_api.company_disclosure_analytics import CompanyDisclosureAnalytics

        original = report('2026-Q3', 'original')
        corrected = report('2026-Q3', 'corrected', date='2026-11-13', value='128.5')
        failed = report('2026-Q2', 'original')
        failed.update(status='acquisition_failed', original=None, facts={}, issues=[{'reason': 'timeout'}])
        other = report('2026-Q3', 'original', company_id=2, unit='百万元')
        companies = SimpleNamespace(list=lambda: [{'id': 1, 'name': '友邦人寿保险有限公司'},
                                                  {'id': 2, 'name': '中国人寿保险股份有限公司'}])
        reader = CompanyDisclosureAnalytics(companies, None, solvency_reports={
            1: [original, corrected, failed, corrected], 2: [other],
        })
        result = reader.read_quarters(1, '2025-Q4', '2026-Q3')
        self.assertEqual([(q['period'], q['status']) for q in result['quarters']],
                         [('2025-Q4', 'coverage_unknown'), ('2026-Q1', 'coverage_unknown'),
                          ('2026-Q2', 'failed'), ('2026-Q3', 'partial')])
        self.assertEqual(result['quarters'][2]['reports'][0]['issues'][0]['reason'], 'timeout')
        before, after = result['quarters'][3]['reports']
        self.assertEqual((before['current'], after['current']), (False, True))
        self.assertEqual(before['facts']['coreSolvencyRatio']['value'], '125.20')
        self.assertEqual(after['facts']['coreSolvencyRatio']['value'], '128.5')
        self.assertEqual(after['facts']['coreSolvencyRatio']['basis'], 'period_end')
        self.assertEqual(after['facts']['riskRatings'][0]['period'], '2026-Q2')
        self.assertEqual(after['facts']['totalAssets'][0]['rawValue'], '9,000')
        self.assertEqual([fact['basis'] for fact in after['facts']['netProfit']], ['quarter', 'year_to_date'])
        self.assertEqual(after['facts']['netProfit'][0]['currency'], 'CNY')
        self.assertEqual(after['subject_scope']['name'], '友邦人寿保险有限公司')
        self.assertEqual(after['report_type'], 'solvency_summary')
        self.assertEqual(after['original']['sha256'], 'corrected')
        self.assertEqual(after['facts']['netProfit'][0]['evidence']['page'], 2)
        self.assertIn('insuranceRevenue', result['quarters'][3]['missing_fields'])
        other_quarter, = reader.read_quarters(2, '2026-Q3', '2026-Q3')['quarters']
        self.assertIsNone(other_quarter['reports'][0]['facts']['netProfit'][0]['currency'])



def dividend_snapshot(snapshot_id, name, rows, *, current=True, scope='product', code=None):
    from baoxian_api.dividend.aia import RATES_URL
    from baoxian_api.dividend.chinalife import RATES_KEY

    company_id = 2 if code else 1
    url = 'https://www.e-chinalife.com/service' if code else RATES_URL
    source = {'url': url, 'sha256': str(snapshot_id)}
    if code:
        source['key'] = RATES_KEY
    return {'id': snapshot_id, 'companyId': company_id, 'productName': name, 'version': 1,
            'current': current, 'source': source, 'capturedAt': '2026-12-05T00:00:00Z',
            'association': [{'companyId': company_id, 'productName': name, 'sourceUrl': url, 'scope': scope,
                             'locator': '/0', 'status': 'unmatched', 'productIds': [], 'officialProductCode': code}],
            'rows': [{**row, 'product_name': name, 'product_code': code} for row in rows]}


def dividend_row(year, value, *, state='published', account='账户甲', kind='cash', present=True, index=0,
                 period_kind='annual'):
    return {'report_year': year, 'period_kind': period_kind, 'source_field_present': present,
            'policy_effective_year': None, 'bonus_source': None, 'layout': 'yearly', 'account': account,
            'locator': f'/0/yearAccountList/{index}/bonusRate',
            'rates': {kind: {'status': state, 'percent': value, 'raw': value}},
            'denominator': {'status': 'definition_only', 'notes': ['官网演示分母']}}


class DividendAnalyticsTest(unittest.TestCase):
    def test_annual_trend_uses_only_comparable_reproducible_samples(self):
        from baoxian_api.company_disclosure_analytics import CompanyDisclosureAnalytics

        options = [
            dividend_snapshot(1, '甲', [dividend_row(2024, '80'), dividend_row(2025, '100', index=1)]),
            dividend_snapshot(2, '乙', [dividend_row(2025, '120')]),
            dividend_snapshot(3, '丙', [dividend_row(2025, '90'), dividend_row(2025, '130', index=1)]),
            dividend_snapshot(4, '丁', [dividend_row(2025, None, state='not_disclosed', present=False)]),
            dividend_snapshot(5, '戊', [dividend_row(2025, None, state='not_applicable')]),
            dividend_snapshot(6, '系列', [dividend_row(2025, '190')], scope='series'),
            dividend_snapshot(7, '甲', [dividend_row(2025, '99')], current=False),
            dividend_snapshot(8, '甲', [dividend_row(2025, '101', account=None, kind='increased')]),
            dividend_snapshot(9, '国寿选项', [
                dividend_row(2025, '118', account=None, kind='dividend'),
                dividend_row(None, '118', account=None, kind='dividend', period_kind='since_2013_cumulative'),
            ], code='SJJ'),
        ]
        companies = SimpleNamespace(list=lambda: [{'id': 1, 'name': '友邦人寿保险有限公司'},
                                                  {'id': 2, 'name': '中国人寿保险股份有限公司'}])
        store = SimpleNamespace(read=lambda company_id: [item for item in options if item['companyId'] == company_id])
        analytics = CompanyDisclosureAnalytics(companies, store)
        result = analytics.read_dividends(1, 2024, 2026)
        self.assertEqual(result['sample_rule']['threshold_percent'], '100')
        group, = [group for group in result['groups'] if group['scope'] == 'product' and group['kind'] == 'cash']
        self.assertEqual(group['account'], '账户甲')
        first, annual, gap = group['years']
        self.assertEqual((first['report_year'], first['quantile_percent']['p50']), (2024, '80'))
        self.assertEqual((annual['observed_count'], annual['disclosed_count'], annual['sample_count']), (5, 3, 2))
        self.assertEqual((annual['attaining_count'], annual['attainment_rate_percent']), (2, '100'))
        self.assertEqual(annual['quantile_percent'], {'p25': '105', 'p50': '110', 'p75': '115'})
        self.assertEqual(annual['exclusions'], {'conflicting_disclosure': 1, 'missing_field': 1, 'not_applicable': 1})
        included = [item for item in annual['samples'] if item['included']]
        self.assertEqual({item['name']: item['percent'] for item in included}, {'甲': '100', '乙': '120'})
        self.assertEqual(included[0]['evidence'][0]['denominator']['notes'], ['官网演示分母'])
        self.assertEqual((gap['report_year'], gap['status'], gap['attainment_rate_percent']), (2026, 'coverage_unknown', None))
        self.assertEqual({(g['scope'], g['kind']) for g in result['groups']},
                         {('product', 'cash'), ('product', 'increased'), ('series', 'cash')})
        china = analytics.read_dividends(2, 2025, 2025)
        item, = china['groups'][0]['years'][0]['samples']
        self.assertEqual((item['product_code'], item['percent'], item['included']), ('SJJ', '118', True))
        self.assertEqual(item['evidence'][0]['association']['productIds'], [])
        self.assertIsNone(china['groups'][0]['account'])



class SecuritiesReportTest(unittest.TestCase):
    def test_securities_columns_keep_consolidated_and_legal_entity_results_separate(self):
        from hashlib import sha256
        from unittest.mock import Mock, patch
        from baoxian_api.company_disclosure_analytics import CompanyDisclosureAnalytics
        from baoxian_api.company_securities_filing import read_securities_filing

        company = {'id': 2, 'name': '中国人寿保险股份有限公司'}
        body = b'fixture PDF'
        original = {'url': 'https://example.org/filing.pdf', 'sha256': sha256(body).hexdigest()}
        pages = [
            '中国人寿保险股份有限公司 2026 年第三季度报告',
            '主要会计数据和财务指标\n单位：人民币百万元\n'
            '项目 年初至 报告期末 （1-9 月） 年初至报告期末 比上年同期 增减变动幅度\n'
            '本报告期 （7-9 月） 本报告期 比上年同期 增减变动幅度\n'
            '归属于母公司股东的净利润 89,430 -46.7% (45,059) 不适用\n'
            '（二）非经常性损益项目和金额',
            '2026 年 9 月 30 日资产负债表(未经审计)\n'
            '(除特别注明外，金额单位为人民币百万元)\n'
            '本集团 本集团 本公司 本公司\n资产总计 8,152,647 7,591,004 7,924,893 7,399,355',
            '2026 年三季度利润表(未经审计)\n(除特别注明外，金额单位为人民币百万元)\n'
            '项目 2026 年 1-9 月 2025 年 1-9 月 2026 年 1-9 月 2025 年 1-9 月\n'
            '本集团 本集团 本公司 本公司\n五、净利润 91,329 169,780 88,729 165,517\n'
            '归属于母公司股东的净利润 89,430 167,804\n少数股东损益 1,899 1,976',
        ]
        with patch('baoxian_api.company_securities_filing.PdfReader') as reader:
            reader.return_value.pages = [Mock(**{'extract_text.return_value': page}) for page in pages]
            filing = read_securities_filing(company, '2026-Q3', original, body)
        analytics = CompanyDisclosureAnalytics(SimpleNamespace(list=lambda: [company]), None,
                                                solvency_reports={2: [report('2026-Q3', 'original', company_id=2)]},
                                                securities_filings={2: [filing]})
        quarter, = analytics.read_quarters(2, '2026-Q3', '2026-Q3')['quarters']
        self.assertEqual(quarter['reports'][0]['report_type'], 'solvency_summary')
        filing, = quarter['securities_filings']
        self.assertEqual(filing['report_type'], 'securities_quarterly_report')
        self.assertEqual([(fact['subject_scope'], fact['value']) for fact in filing['facts']['totalAssets']],
                         [('consolidated_group', '8152647'), ('reporting_company', '7924893')])
        self.assertEqual([(fact['subject_scope'], fact['value']) for fact in filing['facts']['netProfit']],
                         [('consolidated_group', '91329'), ('reporting_company', '88729')])
        self.assertEqual([(fact['basis'], fact['value']) for fact in filing['facts']['netProfitAttributableToParent']],
                         [('year_to_date', '89430'), ('quarter', '-45059')])
        self.assertEqual(filing['facts']['netProfitAttributableToParent'][1]['evidence']['page'], 2)
        self.assertEqual(filing['facts']['totalAssets'][0]['currency'], 'CNY')

        first_quarter_pages = [page.replace('第三季度', '第一季度').replace('1-9', '1-3')
                               for page in (pages[0], pages[3])]
        with patch('baoxian_api.company_securities_filing.PdfReader') as reader:
            reader.return_value.pages = [Mock(**{'extract_text.return_value': page}) for page in first_quarter_pages]
            first = read_securities_filing(company, '2026-Q1', original, body)
        parent, = first['facts']['netProfitAttributableToParent']
        self.assertEqual((parent['basis'], parent['subject_scope'], parent['value']),
                         ('year_to_date', 'consolidated_group', '89430'))
