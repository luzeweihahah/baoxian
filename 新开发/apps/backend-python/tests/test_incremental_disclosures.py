from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import patch

import unittest

from baoxian_api.company_disclosures import _report_facts, _shareholder_facts
from baoxian_api.company_material_coverage import _solvency_scopes
from baoxian_api.company_securities_filing import read_securities_filing


NAME = '中国人寿保险股份有限公司'


def pages(*texts):
    return SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda text=text: text) for text in texts])


class IncrementalDisclosuresTest(unittest.TestCase):
    def test_incomplete_solvency_operating_metrics_are_reported(self):
        with patch('baoxian_api.company_disclosures.PdfReader', return_value=pages(
            f'{NAME}\n2026年第3季度偿付能力报告摘要'
        )):
            _, issues = _report_facts(b'pdf', {'reportPeriod': '2026-Q3', 'version': 'original',
                                             'disclosedOn': '2026-10-31'}, {}, NAME)
        assert {'insuranceRevenue', 'netProfit', 'totalAssets', 'netAssets', 'insuranceContractLiabilities'} <= {
            issue['field'] for issue in issues
        }


    def test_audited_solvency_precedes_original_and_failed_revision_is_visible(self):
        def receipt(version, day, readable=True):
            return dict(companyId=9, status='acquired' if readable else 'acquisition_failed',
                        candidate=dict(kind='solvency', reportPeriod='2025-Q4', version=version, disclosedOn=day),
                        resultPath=version, original={} if not readable else {'url': 'https://example.com/report'},
                        facts=dict(coreSolvencyRatio={}, comprehensiveSolvencyRatio={}) if readable else {}, issues=[])

        scope, = _solvency_scopes(9, [receipt('audited', '2026-04-30'), receipt('original', '2026-05-01'),
                                     receipt('corrected', '2026-05-02', False)], '2025-Q4')
        audit = next(item for item in scope['items'] if item['current'])
        assert audit['evidence']['candidate']['version'] == 'audited'
        assert audit['evidence']['issues'][0]['reason'] == 'preferred_solvency_version_incomplete'


    def check_securities_split_statements(self, title, period, month):
        body = b'pdf'
        with patch('baoxian_api.company_securities_filing.PdfReader', return_value=pages(
            f'{NAME}\n2026 年{title}',
            f'合并资产负债表\n2026年{month}月' + ('30' if month == 6 else '31') +
            '日\n单位：人民币百万元\n资产总计 1,200 1,100\n股东权益合计 100 90',
            f'母公司利润表\n2026年1-{month}月\n单位：人民币百万元\n营业收入 400 300\n净利润 25 21',
        )):
            report = read_securities_filing({'id': 9, 'name': NAME}, period,
                                            {'sha256': sha256(body).hexdigest(), 'url': 'https://example.com/report'}, body)
        assert report['facts']['totalAssets'][0]['subject_scope'] == 'consolidated_group'
        assert report['facts']['netProfit'][0]['subject_scope'] == 'reporting_company'

    def test_securities_accepts_half_and_full_year_split_statements(self):
        self.check_securities_split_statements('半年度报告', '2026-Q2', 6)
        self.check_securities_split_statements('年度报告', '2026-Q4', 12)


    def test_filing_retains_statement_when_half_year_summary_disagrees(self):
        body = b'pdf'
        with patch('baoxian_api.company_securities_filing.PdfReader', return_value=pages(
            f'{NAME} 2026年半年度报告',
            '财务摘要\n单位：人民币百万元\n2026年1-6月 2025年1-6月\n归属于母公司股东的净利润 26 21 10%',
            '截至2026年6月30日止6个月期间合并利润表\n单位：人民币百万元\n归属于母公司股东的净利润 25 21',
        )):
            report = read_securities_filing({'id': 9, 'name': NAME}, '2026-Q2',
                                            {'sha256': sha256(body).hexdigest()}, body)
        self.assertEqual(report['facts']['netProfitAttributableToParent'][0]['value'], '25')
        self.assertEqual(report['issues'][0]['reason'], 'summary_statement_mismatch')
        self.assertEqual(report['issues'][0]['summary']['page'], 2)


    def test_shareholder_table_keeps_the_holder_and_skips_wrapped_headers(self):
        text = ('报告期末所有股东的持股情况及关联方关系\n股东名称 股份类别 年度内出\n'
                '资额变化 年末出资额 年末持股比例 股份状态\n'
                '示例保险有限公司 外资 - 377,740 100% -\n合计 —— - 377,740 100% -')
        row, = _shareholder_facts(text, '2026-Q3', 6)
        self.assertEqual(row['value']['holder'], '示例保险有限公司')
        self.assertEqual(row['value']['percent'], '100')
        self.assertEqual(row['observedOn'], '2026-09-30')
