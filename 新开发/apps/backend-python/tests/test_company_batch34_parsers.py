from hashlib import sha256
import unittest
from unittest.mock import Mock, patch

from baoxian_api.company_disclosures import nci_institution_pdf_facts
from baoxian_api.company_securities_filing import read_securities_filing


class Batch34SecuritiesFilingTests(unittest.TestCase):
    def _run_cover(self, company_name, period, cover_text, *, code=None):
        body = b'%PDF-1.7\nstub'
        src = {'url': 'https://example.test/report.pdf', 'sha256': sha256(body).hexdigest(), 'sizeBytes': len(body)}
        with patch('baoxian_api.company_securities_filing.PdfReader') as reader:
            reader.return_value.pages = [Mock(**{'extract_text.return_value': cover_text})]
            return read_securities_filing(
                {'id': 1, 'name': company_name, 'securitiesCode': code}, period, src, body,
            )

    def test_accepts_nci_reversed_half_year_cover(self):
        report = self._run_cover(
            '新华人寿保险股份有限公司', '2026-Q2',
            '股份代号 : 601336\n新华人寿保险股份有限公司\n半年度报告 2026', code='601336',
        )
        self.assertEqual(report['period'], '2026-Q2')

    def test_accepts_cpic_and_pingan_annual_disclosure_report_covers(self):
        cpic = self._run_cover(
            '中国太平洋人寿保险股份有限公司', '2025-Q4',
            '中国太平洋人寿保险股份有限公司\n2025年度信息披露报告\n2026年4月24日',
        )
        pingan = self._run_cover(
            '中国平安人寿保险股份有限公司', '2025-Q4',
            '中国平安人寿保险股份有限公司\nPing An Life\n2025年\n年度信息披露报告',
        )
        self.assertEqual((cpic['period'], pingan['period']), ('2025-Q4', '2025-Q4'))

    def test_parses_nci_license_and_relocation_pdf_notices(self):
        license_text = (
            '关于新华人寿保险股份有限公司扬州中心支公司换发保险许可证的公告\n'
            '机构名称：新华人寿保险股份有限公司扬州中心支公司\n'
            '批准日期：2002 年 07 月 18 日\n'
            '机构住所：江苏省扬州市邗江区文昌中路 571 号\n'
            '机构编码：000019321000\n发证机关：国家金融监督管理总局扬州监管分局\n'
            '许可证编号：00157977\n许可证颁发日期：2025 年 08 月 27 日\n'
        )
        reloc_text = (
            '关于新华人寿保险股份有限公司北镇支公司变更营业场所的公告\n'
            '机构名称：新华人寿保险股份有限公司北镇支公司\n'
            '批准日期：2015 年 06 月 29 日\n'
            '机构住所：辽宁省锦州市北镇市中兴街 146 号\n'
            '机构编码：000019210782\n发证机关：国家金融监督管理总局锦州监管分局\n'
            '许可证编号：00156178\n许可证颁发日期：2025 年 10 月 10 日\n'
        )
        with patch('baoxian_api.company_disclosures.PdfReader') as reader:
            reader.return_value.pages = [Mock(**{'extract_text.return_value': license_text})]
            facts1 = nci_institution_pdf_facts(b'%PDF-1.7\n1', '新华人寿保险股份有限公司')
            reader.return_value.pages = [Mock(**{'extract_text.return_value': reloc_text})]
            facts2 = nci_institution_pdf_facts(b'%PDF-1.7\n2', '新华人寿保险股份有限公司')
        self.assertEqual((facts1[0]['value']['institutionKey'], facts1[1]['value']['event'],
                          facts1[1]['dates']['issuedOn']), ('000019321000', 'license_reissued', '2025-08-27'))
        self.assertEqual((facts2[0]['value']['institutionKey'], facts2[1]['value']['event'],
                          facts2[1]['value']['current']['licenseSerial']), ('000019210782', 'relocation', '00156178'))
