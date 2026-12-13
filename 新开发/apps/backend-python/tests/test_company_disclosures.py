import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import httpx

from baoxian_api.company_disclosures import (
    AiaCompanyDisclosures, CPIC_SOLVENCY_URL, CpicCompanyDisclosures,
    NCI_SOLVENCY_URL, NciCompanyDisclosures, PICC_SOLVENCY_URL, PiccCompanyDisclosures,
    PINGAN_PROFILE_URL, PINGAN_SOLVENCY_URL, PingAnCompanyDisclosures,
    POST_SOLVENCY_URL, PostCompanyDisclosures, PROFILE_URL, SOLVENCY_URL,
    SUN_ARTICLE_API_URL, SunCompanyDisclosures, TAIKANG_SOLVENCY_URL, TaikangCompanyDisclosures,
)
from baoxian_api.company_gateway import CompanyHttpGateway


def listing(*rows):
    entries = ''.join(f'<tr><td><a href="{url}">{title}</a></td><td>{date}</td></tr>'
                      for title, url, date in rows)
    return f'<table><thead><tr><th>公告</th><th>更新日期</th></tr></thead><tbody>{entries}</tbody></table>'


def profile_row(label, *values):
    paragraphs = ''.join(f'<p>{value}</p>' for value in values)
    return f'<div class="cmp-flexbox"><div><p>{label}</p></div><div>{paragraphs}</div></div>'


class CompanyDisclosureTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.routes, self.calls, self.waits = {}, [], []
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name)

        async def respond(request):
            self.calls.append(str(request.url))
            return self.routes[str(request.url)]

        async def wait(host, interval):
            self.waits.append((host, interval))

        client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        self.addAsyncCleanup(client.aclose)
        gateway = CompanyHttpGateway(client, lambda: {
            'retryAttempts': 1, 'domainIntervalMs': 2, 'requestTimeoutMs': 3000,
        }, wait)
        self.service = AiaCompanyDisclosures(132, gateway=gateway, output_dir=self.output)

    def html(self, url, html):
        self.routes[url] = httpx.Response(200, text=html, headers={'content-type': 'text/html; charset=utf-8'})

    def read_result(self, result):
        path = Path(result['resultPath'])
        self.assertFalse(path.is_absolute())
        self.assertEqual(json.loads((self.output / path).read_text(encoding='utf-8')), result)

    async def test_discovers_only_requested_periods_and_preserves_report_versions(self):
        self.html(SOLVENCY_URL, listing(
            ('2026年3季度偿付能力报告摘要（更正）', '/corrected.pdf', '2026-11-13'),
            ('2026年3季度偿付能力报告摘要', '/original.pdf', '2026-10-30'),
            ('2026年2季度偿付能力报告摘要', '/q2.pdf', '2026-08-20'),
            ('2026年1季度偿付能力报告摘要', '/q1.pdf', '2026-04-30'),
        ))
        result = await self.service.discover(kind='solvency', periods=['2026-Q2', '2026-Q3', '2026-Q4'])
        self.assertEqual(result['companyId'], 132)
        self.assertEqual(result['status'], 'searched')
        self.assertEqual(result['unmatchedPeriods'], ['2026-Q4'])
        self.assertEqual([(c['reportPeriod'], c['version'], c['disclosedOn']) for c in result['candidates']], [
            ('2026-Q3', 'corrected', '2026-11-13'), ('2026-Q3', 'original', '2026-10-30'),
            ('2026-Q2', 'original', '2026-08-20'),
        ])
        self.assertEqual(len({c['candidateId'] for c in result['candidates']}), 3)
        self.assertEqual(result['candidates'][1]['listingRow'], 2)
        self.assertEqual(self.calls, [SOLVENCY_URL])
        source = result['source']
        self.assertEqual(hashlib.sha256((self.output / source['path']).read_bytes()).hexdigest(), source['sha256'])
        self.read_result(result)

    async def test_profile_keeps_legal_and_predecessor_dates_and_amount_unit(self):
        html = '<p>更新日期：2026-11-19</p>' + ''.join([
            profile_row('公司名称', '友邦人寿保险有限公司（友邦人寿）'),
            profile_row('注册资本', '人民币 377739.9440 万'),
            profile_row('成立时间', '2020 年 7 月 9 日', '1992 年 9 月 29 日，友邦保险有限公司上海分公司成立。'
                        '2020 年 6 月 17 日，友邦保险有限公司获得批复。'),
            profile_row('法定代表人', '余宏'),
        ])
        self.html(PROFILE_URL, html)
        discovery = await self.service.discover(kind='profile')
        result = await self.service.acquire(discovery['candidates'][0]['candidateId'])
        self.assertEqual(result['status'], 'acquired')
        self.assertEqual(result['candidate']['disclosedOn'], '2026-11-19')
        facts = result['facts']
        self.assertEqual(facts['legalName']['value'], '友邦人寿保险有限公司')
        self.assertEqual(facts['establishedOn']['value'], '2020-07-09')
        self.assertEqual(facts['predecessor']['value'], '友邦保险有限公司上海分公司')
        self.assertEqual(facts['predecessorEstablishedOn']['value'], '1992-09-29')
        capital = facts['registeredCapital']
        self.assertEqual((capital['value'], capital['unit'], capital['currency']), ('377739.9440', '万', '人民币'))
        self.assertEqual(facts['officialWebsite']['value'], 'https://www.aia.com.cn')
        self.assertEqual(capital['evidence']['row'], '注册资本')
        self.assertEqual(capital['evidence']['sha256'], hashlib.sha256(html.encode()).hexdigest())
        self.assertEqual(self.calls, [PROFILE_URL])
        self.read_result(result)

    async def test_acquires_pdf_in_deep_task_dir_and_keeps_explicit_rating_periods(self):
        self.output = (self.output / 'orca' / 'workspaces' / '保险项目' / 'upstream-review-engineering'
                       / '新开发' / '.runtime')
        self.output = self.output / ('t' * (194 - len(str(self.output)) - 3)) / 'd'
        self.assertEqual(len(str(self.output)), 194)
        self.service = AiaCompanyDisclosures(132, gateway=self.service.gateway, output_dir=self.output)
        directory_html = listing(('2026年3季度偿付能力报告摘要（更正）', '/corrected.pdf', '2026-11-13'))
        self.html(SOLVENCY_URL, directory_html)
        body = b'%PDF-1.7\nbody'
        self.routes['https://www.aia.com.cn/corrected.pdf'] = httpx.Response(200, content=body)
        discovery = await self.service.discover(kind='solvency', periods=['2026-Q3'])
        self.read_result(discovery)
        pages = [
            '保险公司偿付能力报告摘要\n友邦人寿保险有限公司\n2026 第 3 季度',
            '三、主要指标表\n（一）偿付能力充足率指标\n单位：万元、%\n项目 本季度数 上季度数 下季度预测数\n'
            '核心偿付能力充足率 225.02% 245.19% 228.48%\n综合偿付能力充足率 317.40% 347.60% 321.84%',
            '五、风险综合评级（分类监管）\n（一）最近两次风险综合评级结果\n'
            '本公司在 2026 年第 1 季度风险综合评级 （IRR）结果为 AA 级，在 2026 年第 2 季度\n'
            '风险综合评级（ IRR）结果为 AAA 级。\n（二）公司已经采取或者拟采取的改进措施',
        ]
        with patch('baoxian_api.company_disclosures.PdfReader') as reader:
            reader.return_value.pages = [Mock(**{'extract_text.return_value': text}) for text in pages]
            result = await self.service.acquire(discovery['candidates'][0]['candidateId'])
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['candidate']['version'], 'corrected')
        core = result['facts']['coreSolvencyRatio']
        self.assertEqual((core['period'], core['value'], core['unit']), ('2026-Q3', '225.02', '%'))
        self.assertEqual(result['facts']['comprehensiveSolvencyRatio']['value'], '317.40')
        self.assertEqual([(r['period'], r['value']) for r in result['facts']['riskRatings']], [
            ('2026-Q1', 'AA'), ('2026-Q2', 'AAA'),
        ])
        self.assertEqual(core['evidence']['page'], 2)
        self.assertEqual(core['evidence']['column'], '本季度数')
        self.assertEqual(result['facts']['riskRatings'][-1]['evidence']['page'], 3)
        source = result['original']
        self.assertEqual(source['sha256'], hashlib.sha256(body).hexdigest())
        self.assertEqual(source['sha256'], core['evidence']['sha256'])
        self.assertEqual(source['path'], core['evidence']['path'])
        self.assertEqual((self.output / source['path']).read_bytes(), body)
        listing_source = result['candidate']['disclosure']
        self.assertEqual((self.output / listing_source['path']).read_bytes(), directory_html.encode('utf-8'))
        self.assertEqual(listing_source['sha256'], hashlib.sha256(directory_html.encode('utf-8')).hexdigest())
        self.assertEqual(self.waits, [('www.aia.com.cn', 2)] * 2)
        self.read_result(discovery)
        self.read_result(result)

    async def test_query_failure_is_distinct_from_a_searched_period_without_a_match(self):
        self.html(SOLVENCY_URL, '<html><p>请稍后重试</p></html>')
        failed = await self.service.discover(kind='solvency', periods=['2026-Q3'])
        self.assertEqual(failed['status'], 'query_failed')
        self.assertEqual(failed['issues'][0]['reason'], 'missing_disclosure_table')
        self.assertEqual(failed['unmatchedPeriods'], [])
        self.read_result(failed)
        self.html(SOLVENCY_URL, listing(('2026年2季度偿付能力报告摘要', '/q2.pdf', '2026-08-20')))
        empty = await self.service.discover(kind='solvency', periods=['2026-Q3'])
        self.assertEqual((empty['status'], empty['unmatchedPeriods']), ('searched', ['2026-Q3']))

    async def test_acquisition_rejects_unknown_reference_and_records_pdf_format_failure(self):
        self.html(SOLVENCY_URL, listing(
            ('2026年3季度偿付能力报告摘要', '/q3.pdf', '2026-10-30'),
            ('2026年3季度偿付能力报告摘要（更正）', 'https://external.test/other.pdf', '2026-11-13'),
        ))
        url = 'https://www.aia.com.cn/q3.pdf'
        self.html(url, '<p>非 PDF</p>')
        discovery = await self.service.discover(kind='solvency', periods=['2026-Q3'])
        self.assertEqual((discovery['status'], len(discovery['candidates'])), ('partial', 1))
        with self.assertRaisesRegex(ValueError, 'discovery'):
            await self.service.acquire(url)
        result = await self.service.acquire(discovery['candidates'][0]['candidateId'])
        self.assertEqual((result['status'], result['original']), ('acquisition_failed', None))
        self.assertEqual(result['issues'][0]['reason'], 'format')
        self.assertEqual(self.calls, [SOLVENCY_URL, url])
        self.read_result(result)

    async def test_preserves_partial_report_facts_and_pdf_when_one_rating_is_unresolved(self):
        self.html(SOLVENCY_URL, listing(('2026年2季度偿付能力报告摘要', '/report.pdf', '2026-08-20')))
        self.routes['https://www.aia.com.cn/report.pdf'] = httpx.Response(200, content=b'%PDF-1.7\nbody')
        discovery = await self.service.discover(kind='solvency', periods=['2026-Q2'])
        pages = [
            '保险公司偿付能力报告摘要\n友邦人寿保险有限公司\n2026 第 2 季度',
            '（一）偿付能力充足率指标\n项目 本季度数 上季度数 下季度预测数\n'
            '核心偿付能力充足率 245.19% 206.74% 228.07%\n综合偿付能力充足率 - 307.22% 325.44%',
            '（一）最近两次风险综合评级结果\n本公司在 2026 年第 1 季度风险综合评级（IRR）结果为 AA 级。'
            '\n（二）公司已经采取或者拟采取的改进措施\n2025 年第 4 季度风险综合评级（IRR）结果为 AA 级。',
        ]
        with patch('baoxian_api.company_disclosures.PdfReader') as reader:
            reader.return_value.pages = [Mock(**{'extract_text.return_value': text}) for text in pages]
            result = await self.service.acquire(discovery['candidates'][0]['candidateId'])
        self.assertEqual(result['status'], 'partial')
        self.assertTrue((self.output / result['original']['path']).is_file())
        self.assertEqual(result['facts']['coreSolvencyRatio']['value'], '245.19')
        self.assertEqual(len(result['facts']['riskRatings']), 1)
        self.assertEqual({issue['field'] for issue in result['issues']},
                         {'comprehensiveSolvencyRatio', 'riskRatings', 'insuranceRevenue', 'netProfit',
                          'totalAssets', 'netAssets', 'insuranceContractLiabilities'})
        self.read_result(result)

    async def test_cpic_discovers_and_acquires_quarterly_solvency_summary(self):
        service = CpicCompanyDisclosures(133, gateway=self.service.gateway, output_dir=self.output)
        self.html(CPIC_SOLVENCY_URL, (
            '<ul>'
            '<li><a href="/upload/resources/file/2026/10/28/107515.pdf">'
            '中国太平洋人寿保险股份有限公司2026年第3季度偿付能力报告摘要</a></li>'
            '<li><a href="/upload/resources/file/2026/10/28/107515.pdf">点击下载</a></li>'
            '<li><a href="/upload/resources/file/2026/08/27/105714.pdf">'
            '中国太平洋人寿保险股份有限公司2026年第2季度偿付能力报告摘要</a></li>'
            '</ul>'
        ))
        pdf_url = 'https://www.cpic.com.cn/upload/resources/file/2026/10/28/107515.pdf'
        self.routes[pdf_url] = httpx.Response(200, content=b'%PDF-1.5\ncpic')
        discovery = await service.discover(kind='solvency', periods=['2026-Q3'])
        self.assertEqual((discovery['status'], discovery['unmatchedPeriods']), ('searched', []))
        self.assertEqual(len(discovery['candidates']), 1)
        self.assertEqual(discovery['candidates'][0]['disclosedOn'], '2026-10-28')
        pages = [
            '偿付能力季度报告摘要\n中国太平洋人寿保险股份有限公司\n2026 年第 3 季度',
            '（一）偿付能力充足率指标\n指标名称 本季度末数 上季度末数 下季度末预测数\n'
            '核心偿付能力充足率（%） 144% 143% 150%\n综合偿付能力充足率（%） 207% 209% 211%',
            '（四）主要经营指标\n指标名称 本季度(末)数 本年累计数\n'
            '保险业务收入（万元） 6,711,152 22,839,994\n净利润（万元） 539,698 2,930,460\n'
            '总资产（万元） 291,823,711 291,823,711\n净资产（万元） 19,344,395 19,344,395\n'
            '保险合同负债（万元） 253,523,973 253,523,973',
            '（一）最近两次风险综合评级结果\n'
            '我司2026 年 1 季度以及 2 季度的风险综合评级结果分别为 AA、AA。\n（二）改进措施',
        ]
        with patch('baoxian_api.company_disclosures.PdfReader') as reader:
            reader.return_value.pages = [Mock(**{'extract_text.return_value': text}) for text in pages]
            result = await service.acquire(discovery['candidates'][0]['candidateId'])
        self.assertEqual((result['status'], result['issues']), ('acquired', []))
        self.assertEqual(result['facts']['coreSolvencyRatio']['value'], '144')
        self.assertEqual(result['facts']['comprehensiveSolvencyRatio']['value'], '207')
        self.assertEqual([(r['period'], r['value']) for r in result['facts']['riskRatings']],
                         [('2026-Q1', 'AA'), ('2026-Q2', 'AA')])

    async def test_pingan_discovers_and_acquires_company_profile(self):
        service = PingAnCompanyDisclosures(135, gateway=self.service.gateway, output_dir=self.output)
        html = (
            '<body><p>一、法定名称：<br>[中文全称]：中国平安人寿保险股份有限公司；<br>'
            '[中文简称]：平安人寿、平安寿险；<br>二、注册资本：<br>公司注册资本为人民币36,002,643,171元。<br>'
            '三、注册地：<br>深圳市福田区福田街道益田路5033号平安金融中心。<br>'
            '四、成立时间：<br>公司以发起方式设立，并于2002年12月17日在国家工商行政管理总局登记注册。<br>'
            '六、法定代表人：<br>公司法定代表人为蔡霆。</p></body>'
        )
        self.html(PINGAN_PROFILE_URL, html)
        discovery = await service.discover(kind='profile')
        self.assertEqual(discovery['status'], 'searched')
        result = await service.acquire(discovery['candidates'][0]['candidateId'])
        self.assertEqual((result['status'], result['issues']), ('acquired', []))
        facts = result['facts']
        self.assertEqual(facts['legalName']['value'], '中国平安人寿保险股份有限公司')
        self.assertEqual(facts['aliases']['value'], ['平安人寿', '平安寿险'])
        self.assertEqual((facts['registeredCapital']['value'], facts['registeredCapital']['unit']),
                         ('36002643171', '元'))
        self.assertEqual(facts['establishedOn']['value'], '2002-12-17')
        self.assertEqual(facts['legalRepresentative']['value'], '蔡霆')

    async def test_picc_post_taikang_and_sun_solvency_discovery(self):
        picc = PiccCompanyDisclosures(136, gateway=self.service.gateway, output_dir=self.output)
        self.html(PICC_SOLVENCY_URL, (
            '<a href="/picclifewebsite/webfile//upload/2026/10-30/q3.pdf">'
            '中国人民人寿保险股份有限公司2026年第3季度偿付能力报告摘要</a>'
        ))
        r_picc = await picc.discover(kind='solvency', periods=['2026-Q3'])
        self.assertEqual((r_picc['status'], len(r_picc['candidates'])), ('searched', 1))
        self.assertEqual(r_picc['candidates'][0]['disclosedOn'], '2026-10-30')

        post = PostCompanyDisclosures(137, gateway=self.service.gateway, output_dir=self.output)
        self.html(POST_SOLVENCY_URL, (
            '<a href="./202610/P020261030.pdf">'
            '2026年第4号-偿付能力-中邮人寿保险股份有限公司2026年3季度偿付能力报告摘要 2026-10-30</a>'
        ))
        r_post = await post.discover(kind='solvency', periods=['2026-Q3'])
        self.assertEqual((r_post['status'], len(r_post['candidates'])), ('searched', 1))
        self.assertEqual(r_post['candidates'][0]['disclosedOn'], '2026-10-30')

        taikang = TaikangCompanyDisclosures(138, gateway=self.service.gateway, output_dir=self.output)
        self.html(TAIKANG_SOLVENCY_URL, (
            '<a href="/uploader/informationFile/2026/10/30/q3.pdf">'
            '泰康人寿保险有限责任公司2026年第3季度偿付能力报告摘要</a>'
            '<a href="/uploader/informationFile/2026/04/30/q4_audited.pdf">'
            '泰康人寿保险有限责任公司2025年第4季度偿付能力报告摘要（审计后）</a>'
        ))
        r_tk = await taikang.discover(kind='solvency', periods=['2025-Q4', '2026-Q3'])
        self.assertEqual((r_tk['status'], len(r_tk['candidates'])), ('searched', 2))
        self.assertEqual([c['version'] for c in r_tk['candidates']], ['original', 'audited'])

        sun = SunCompanyDisclosures(139, gateway=self.service.gateway, output_dir=self.output)
        self.routes[SUN_ARTICLE_API_URL] = httpx.Response(200, json={
            'data': {'list': [
                {'title': '阳光人寿保险股份有限公司2026年第3季度偿付能力报告摘要',
                 'publishTime': '2026-10-30', 'fileUrl': 'https://static.sinosig.com/solvency/2026q3.pdf'},
            ]},
        })
        r_sun = await sun.discover(kind='solvency', periods=['2026-Q3'])
        self.assertEqual((r_sun['status'], len(r_sun['candidates'])), ('searched', 1))
        self.assertEqual(r_sun['candidates'][0]['disclosedOn'], '2026-10-30')

    async def test_nci_filters_group_summary_and_follows_prior_year_tab(self):
        service = NciCompanyDisclosures(134, gateway=self.service.gateway, output_dir=self.output)
        self.html(NCI_SOLVENCY_URL, (
            '<div><a href="/node/378?p0=30">2026</a><a href="/node/378?p0=29">2025</a></div>'
            '<a href="https://static-cdn.newchinalife.com/ncl/pdf/20261030/q3.pdf">'
            '新华人寿保险股份有限公司2026年第三季度偿付能力季度报告摘要 2026-10-30</a>'
            '<a href="https://static-cdn.newchinalife.com/ncl/pdf/20260930/group.pdf">'
            '新华人寿保险股份有限公司2026年半年度集团偿付能力报告摘要 2026-09-30</a>'
        ))
        self.html('https://www.newchinalife.com/node/378?p0=29', (
            '<a href="https://static-cdn.newchinalife.com/ncl/pdf/20260327/q4.pdf">'
            '新华人寿保险股份有限公司2025年第四季度偿付能力季度报告摘要 2026-03-27</a>'
        ))
        pdf_url = 'https://static-cdn.newchinalife.com/ncl/pdf/20261030/q3.pdf'
        self.routes[pdf_url] = httpx.Response(200, content=b'%PDF-1.7\nnci')
        discovery = await service.discover(kind='solvency', periods=['2025-Q4', '2026-Q3'])
        self.assertEqual((discovery['status'], discovery['unmatchedPeriods']), ('searched', []))
        self.assertEqual([c['reportPeriod'] for c in discovery['candidates']], ['2026-Q3', '2025-Q4'])
        pages = [
            '新华人寿保险股份有限公司\n2026 年第三季度\n偿付能力季度报告摘要',
            '（一）偿付能力充足率 指标\n行次 项目 本季度末 上季度末 下季度末预测\n'
            '6 核心偿付能力充足率 126.17% 126.21% 119.94%\n8 综合偿付能力充足率 191.97% 195.74% 182.18%',
            '（四）主要经营指标\n指标名称 本季度（末） 本年度累计\n'
            '1.保险业务收入（百万元） 49,171 178,741\n2.净利润（百万元） 234 21,970\n'
            '3.总资产（百万元） 1,952,919 1,952,919\n4.净资产（百万元） 131,732 131,732\n'
            '5.保险合同负债（百万元） 1,653,202 1,653,202',
            '（一）最近两次的风险综合评级结果\n'
            '公司 2026 年一季度风险综合评级（分类监管）结果为 BBB 类，2026 年二季度风险综合评级（分类监管）结果为 BBB 类。\n（二）改进措施',
        ]
        with patch('baoxian_api.company_disclosures.PdfReader') as reader:
            reader.return_value.pages = [Mock(**{'extract_text.return_value': text}) for text in pages]
            result = await service.acquire(discovery['candidates'][0]['candidateId'])
        self.assertEqual((result['status'], result['issues']), ('acquired', []))
        self.assertEqual(result['facts']['coreSolvencyRatio']['value'], '126.17')
        self.assertEqual([(r['period'], r['value'], r['unit']) for r in result['facts']['riskRatings']],
                         [('2026-Q1', 'BBB', '类'), ('2026-Q2', 'BBB', '类')])

    async def test_pingan_discovers_via_post_json_and_normalizes_fullwidth_percent(self):
        service = PingAnCompanyDisclosures(135, gateway=self.service.gateway, output_dir=self.output)
        pdf_url = 'https://cdn.life.pingan.com/ilifecore/common/202610290917.pdf'
        self.routes[PINGAN_SOLVENCY_URL] = httpx.Response(200, json={
            'CODE': '00', 'MSG': '成功', 'DATA': [
                {'title': '2026年第3季度偿付能力季度报告摘要', 'publishTime': '2026-10-29', 'dmzUrl': pdf_url},
                {'title': '2026年第2季度偿付能力季度报告摘要', 'publishTime': '2026-08-21',
                 'dmzUrl': 'https://cdn.life.pingan.com/ilifecore/common/q2.pdf'},
            ],
        })
        self.routes[pdf_url] = httpx.Response(200, content=b'%PDF-1.7\npa')
        discovery = await service.discover(kind='solvency', periods=['2026-Q3'])
        self.assertEqual((discovery['status'], discovery['unmatchedPeriods']), ('searched', []))
        self.assertEqual(discovery['candidates'][0]['disclosedOn'], '2026-10-29')
        pages = [
            '中国平安人寿保险股份有限公司\n2026年第3季度\n偿付能力季度报告摘要',
            '（一）主要偿付能力指标\n指标名称 本季度末数 上季度末数 下季度末预测数\n'
            '核心偿付能力充足率（％） 137.73 133.82 132.16\n综合偿付能力充足率（％） 187.60 185.46 181.89',
            '（四）主要经营指标\n指标名称 本季度（末）数 本年累计数\n'
            '保险业务收入（万元） 14,928,066 49,169,239\n净利润（万元） -561,747 5,760,062\n'
            '总资产（万元） 622,237,787 622,237,787\n净资产（万元） 46,198,443 46,198,443\n'
            '保险合同负债（万元） 547,304,298 547,304,298',
            '（一）最近两次风险综合评级结果\n'
            '本公司 2026 年第一季度、2026 年第二季度风险综合评级结果为 AA 级。\n（二）自评估',
        ]
        with patch('baoxian_api.company_disclosures.PdfReader') as reader:
            reader.return_value.pages = [Mock(**{'extract_text.return_value': text}) for text in pages]
            result = await service.acquire(discovery['candidates'][0]['candidateId'])
        self.assertEqual((result['status'], result['issues']), ('acquired', []))
        core = result['facts']['coreSolvencyRatio']
        self.assertEqual((core['value'], core['unit']), ('137.73', '%'))
        self.assertEqual(result['facts']['netProfit'][0]['value'], '-561747')
        self.assertEqual([(r['period'], r['value']) for r in result['facts']['riskRatings']],
                         [('2026-Q1', 'AA'), ('2026-Q2', 'AA')])

    async def test_pingan_discovers_and_acquires_company_profile(self):
        service = PingAnCompanyDisclosures(135, gateway=self.service.gateway, output_dir=self.output)
        html = (
            '<body><p>一、法定名称：<br>[中文全称]：中国平安人寿保险股份有限公司；<br>'
            '[中文简称]：平安人寿、平安寿险；<br>二、注册资本：<br>公司注册资本为人民币36,002,643,171元。<br>'
            '三、注册地：<br>深圳市福田区福田街道益田路5033号平安金融中心。<br>'
            '四、成立时间：<br>公司以发起方式设立，并于2002年12月17日在国家工商行政管理总局登记注册。<br>'
            '六、法定代表人：<br>公司法定代表人为蔡霆。</p></body>'
        )
        self.html(PINGAN_PROFILE_URL, html)
        discovery = await service.discover(kind='profile')
        self.assertEqual(discovery['status'], 'searched')
        result = await service.acquire(discovery['candidates'][0]['candidateId'])
        self.assertEqual((result['status'], result['issues']), ('acquired', []))
        facts = result['facts']
        self.assertEqual(facts['legalName']['value'], '中国平安人寿保险股份有限公司')
        self.assertEqual(facts['aliases']['value'], ['平安人寿', '平安寿险'])
        self.assertEqual((facts['registeredCapital']['value'], facts['registeredCapital']['unit']),
                         ('36002643171', '元'))
        self.assertEqual(facts['establishedOn']['value'], '2002-12-17')
        self.assertEqual(facts['legalRepresentative']['value'], '蔡霆')

    async def test_picc_post_taikang_and_sun_solvency_discovery(self):
        picc = PiccCompanyDisclosures(136, gateway=self.service.gateway, output_dir=self.output)
        self.html(PICC_SOLVENCY_URL, (
            '<a href="/picclifewebsite/webfile//upload/2026/10-30/q3.pdf">'
            '中国人民人寿保险股份有限公司2026年第3季度偿付能力报告摘要</a>'
        ))
        r_picc = await picc.discover(kind='solvency', periods=['2026-Q3'])
        self.assertEqual((r_picc['status'], len(r_picc['candidates'])), ('searched', 1))
        self.assertEqual(r_picc['candidates'][0]['disclosedOn'], '2026-10-30')

        post = PostCompanyDisclosures(137, gateway=self.service.gateway, output_dir=self.output)
        self.html(POST_SOLVENCY_URL, (
            '<a href="./202610/P020261030.pdf">'
            '2026年第4号-偿付能力-中邮人寿保险股份有限公司2026年3季度偿付能力报告摘要 2026-10-30</a>'
        ))
        r_post = await post.discover(kind='solvency', periods=['2026-Q3'])
        self.assertEqual((r_post['status'], len(r_post['candidates'])), ('searched', 1))
        self.assertEqual(r_post['candidates'][0]['disclosedOn'], '2026-10-30')

        taikang = TaikangCompanyDisclosures(138, gateway=self.service.gateway, output_dir=self.output)
        self.html(TAIKANG_SOLVENCY_URL, (
            '<a href="/uploader/informationFile/2026/10/30/q3.pdf">'
            '泰康人寿保险有限责任公司2026年第3季度偿付能力报告摘要</a>'
            '<a href="/uploader/informationFile/2026/04/30/q4_audited.pdf">'
            '泰康人寿保险有限责任公司2025年第4季度偿付能力报告摘要（审计后）</a>'
        ))
        r_tk = await taikang.discover(kind='solvency', periods=['2025-Q4', '2026-Q3'])
        self.assertEqual((r_tk['status'], len(r_tk['candidates'])), ('searched', 2))
        self.assertEqual([c['version'] for c in r_tk['candidates']], ['original', 'audited'])

        sun = SunCompanyDisclosures(139, gateway=self.service.gateway, output_dir=self.output)
        self.routes[SUN_ARTICLE_API_URL] = httpx.Response(200, json={
            'data': {'list': [
                {'title': '阳光人寿保险股份有限公司2026年第3季度偿付能力报告摘要',
                 'publishTime': '2026-10-30', 'fileUrl': 'https://static.sinosig.com/solvency/2026q3.pdf'},
            ]},
        })
        r_sun = await sun.discover(kind='solvency', periods=['2026-Q3'])
        self.assertEqual((r_sun['status'], len(r_sun['candidates'])), ('searched', 1))
        self.assertEqual(r_sun['candidates'][0]['disclosedOn'], '2026-10-30')
