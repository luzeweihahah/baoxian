import json
import unittest

import httpx

from baoxian_api.dividend.cpic import (
    API_BASE as CPIC_API, COMPANY as CPIC, CpicDividendHistoryProcessor,
)
from baoxian_api.dividend.nci import (
    COMPANY as NCI, PAGE_URL as NCI_URL, NciDividendHistoryProcessor,
)
from baoxian_api.dividend.pingan import (
    API_BASE as PA_API, COMPANY as PINGAN, PingAnDividendHistoryProcessor,
)
from baoxian_api.dividend.post import (
    COMPANY as POST, PAGE_URL as POST_URL, PostDividendHistoryProcessor,
)
from baoxian_api.dividend.taikang import (
    COMPANY as TAIKANG, PAGE_URL as TAIKANG_URL, TaikangDividendHistoryProcessor,
)


class _MemoryStorage:
    def __init__(self):
        self.objects = {}

    async def put_if_absent(self, key, body, content_type):
        self.objects.setdefault(key, (body, content_type))


class _MemoryStore:
    def __init__(self, companies):
        self._companies = companies
        self.published = []

    def list(self):
        return self._companies

    def publish(self, company_id, query_name, source, rows, association):
        version = len([p for p in self.published if p['companyId'] == company_id and p['queryName'] == query_name]) + 1
        entry = {
            'id': len(self.published) + 1, 'version': version, 'created': True,
            'companyId': company_id, 'queryName': query_name, 'source': source, 'rows': rows,
        }
        self.published.append(entry)
        return {'id': entry['id'], 'version': version, 'created': True}


class MultiInsurerDividendTests(unittest.IsolatedAsyncioTestCase):
    async def test_nci_catalog_and_selected_product_history(self):
        catalog_html = (
            '<select><option>请选择</option>'
            '<option>财富恒盈年金保险（分红型）</option>'
            '<option>宏腾世家终身寿险（分红型）</option></select>'
        )
        detail_html = (
            '<div class="presentationList"><table class="nci-table">'
            '<thead><tr><th>产品名称</th><th>分红年度</th><th>现金红利实现率</th></tr></thead>'
            '<tbody><tr><td rowspan="2">财富恒盈年金保险（分红型）</td><td>2025</td><td>118%</td></tr>'
            '<tr><td>2024</td><td>95%</td></tr></tbody></table></div>'
        )

        def respond(request):
            if request.url.params.get('productName') == '财富恒盈年金保险（分红型）':
                return httpx.Response(200, text=detail_html)
            if str(request.url) == NCI_URL:
                return httpx.Response(200, text=catalog_html)
            return httpx.Response(404)

        store = _MemoryStore([{'id': 10, 'name': NCI}])
        storage = _MemoryStorage()
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            proc = NciDividendHistoryProcessor(store, storage, client)
            receipt = await proc.process(10, names=['财富恒盈年金保险（分红型）', '不存在的产品'])
        self.assertEqual(receipt['status'], 'partial_failed')
        self.assertEqual(len(receipt['snapshots']), 1)
        self.assertEqual(receipt['failures'][0]['reason'], 'unknown_nci_product')
        detail_pub = next(p for p in store.published if p['queryName'] == '财富恒盈年金保险（分红型）')
        self.assertEqual([(r['report_year'], r['rates']['cash']['percent']) for r in detail_pub['rows']],
                         [(2025, '118'), (2024, '95')])
        self.assertIn(detail_pub['source']['storageKey'], storage.objects)

    async def test_cpic_paginated_catalog_and_multi_indicator_rates(self):
        def respond(request):
            path = str(request.url).split('?', 1)[0]
            q = request.url.params
            if path == f'{CPIC_API}/productNames':
                if q.get('type') == '1':
                    return httpx.Response(200, json={
                        'resCode': '1', 'totalNum': '1', 'totalPage': 1,
                        'productNames': ['东方红·少年智年金保险（分红型）'],
                    })
                return httpx.Response(200, json={
                    'resCode': '1', 'totalNum': '1', 'totalPage': 1,
                    'productNames': ['传家宝终身寿险（分红型）'],
                })
            if path == f'{CPIC_API}/periods':
                return httpx.Response(200, json={'resCode': '1', 'periods': ['2026']})
            if path == f'{CPIC_API}/effectiveDates':
                if q.get('type') == '2':
                    return httpx.Response(200, json={'resCode': '1', 'effectiveDates': ['2018年7月1日之前']})
                return httpx.Response(200, json={'resCode': '1'})
            if path == f'{CPIC_API}/realizationRates':
                return httpx.Response(200, json={
                    'resCode': '1', 'productName': '传家宝终身寿险（分红型）',
                    'realizationRates': [
                        {'indicatorName': '增额红利实现率', 'realizationRate': '70%', 'version': 6},
                        {'indicatorName': '终了红利实现率', 'realizationRate': '36%', 'version': 6},
                    ],
                })
            return httpx.Response(404)

        store = _MemoryStore([{'id': 11, 'name': CPIC}])
        storage = _MemoryStorage()
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            proc = CpicDividendHistoryProcessor(store, storage, client)
            discover_only = await proc.process(11, discover=True)
            self.assertEqual((discover_only['status'], discover_only['snapshots']), ('completed', []))
            receipt = await proc.process(11, names=['传家宝终身寿险（分红型）'])
        self.assertEqual((receipt['status'], receipt['failures']), ('completed', []))
        detail_pub = next(p for p in store.published if p['queryName'] == '传家宝终身寿险（分红型）')
        row = detail_pub['rows'][0]
        self.assertEqual((row['report_year'], row['effective_date']), (2026, '2018年7月1日之前'))
        self.assertEqual((row['rates']['increased']['percent'], row['rates']['terminal']['percent']), ('70', '36'))
        self.assertIn(detail_pub['source']['storageKey'], storage.objects)

    async def test_pingan_post_catalog_and_product_rates(self):
        def respond(request):
            if str(request.url) == f'{PA_API}/getRatio':
                return httpx.Response(200, json={
                    'CODE': '00', 'MSG': '成功', 'DATA': [
                        {'productName': '平安御享一生终身寿险（分红型）', 'currency': '人民币',
                         'period': ['2024/9/1及以后'], 'accountName': []},
                    ],
                })
            if str(request.url) == f'{PA_API}/getDivFulRatios':
                payload = json.loads(request.content)
                self.assertEqual(payload, {'productName': '平安御享一生终身寿险（分红型）', 'period': '2024/9/1及以后'})
                return httpx.Response(200, json={
                    'CODE': '00', 'MSG': '成功', 'DATA': {
                        'productName': '平安御享一生终身寿险（分红型）', 'currency': '人民币',
                        'period': '2024/9/1及以后',
                        'divFulRatios': [{'fulfillmentRatio': '100.4%', 'divPeriod': '2026/7/1-2027/6/30'}],
                    },
                })
            return httpx.Response(404)

        store = _MemoryStore([{'id': 12, 'name': PINGAN}])
        storage = _MemoryStorage()
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            proc = PingAnDividendHistoryProcessor(store, storage, client)
            receipt = await proc.process(12, names=['平安御享一生终身寿险（分红型）'])
        self.assertEqual((receipt['status'], receipt['failures']), ('completed', []))
        detail_pub = next(p for p in store.published if p['queryName'] == '平安御享一生终身寿险（分红型）')
        row = detail_pub['rows'][0]
        self.assertEqual((row['report_year'], row['div_period']), (2026, '2026/7/1-2027/6/30'))
        self.assertEqual(row['rates']['cash']['percent'], '100.4')
        self.assertIn(detail_pub['source']['storageKey'], storage.objects)

    async def test_taikang_embedded_json_dividend_history(self):
        embedded = json.dumps({
            '泰康康悦人生两全保险（分红型）': {
                '00': {'2025': '28%', '2026': '28%', '最近3年平均': '27%'},
            },
        }, ensure_ascii=False).replace('\\', '\\\\').replace('"', '\\"')
        html = f'<script>productArray = JSON.parse("{embedded}");</script>'

        def respond(request):
            if str(request.url) == TAIKANG_URL:
                return httpx.Response(200, text=html)
            return httpx.Response(404)

        store = _MemoryStore([{'id': 13, 'name': TAIKANG}])
        storage = _MemoryStorage()
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            proc = TaikangDividendHistoryProcessor(store, storage, client)
            receipt = await proc.process(13, names=['泰康康悦人生两全保险（分红型）'])
        self.assertEqual((receipt['status'], receipt['failures']), ('completed', []))
        detail_pub = next(p for p in store.published if p['queryName'] == '泰康康悦人生两全保险（分红型）')
        self.assertEqual(len(detail_pub['rows']), 3)
        annual_2026 = next(r for r in detail_pub['rows'] if r['report_year'] == 2026)
        self.assertEqual(annual_2026['rates']['cash']['percent'], '28')
        self.assertIn(detail_pub['source']['storageKey'], storage.objects)

    async def test_post_annual_notice_dividend_history(self):
        index_html = (
            '<a href="./202508/t20250814_9654.html">'
            '中邮人寿保险股份有限公司关于2025年度宣告红利实现率信息披露公告</a>'
        )
        notice_html = (
            "<script>if (name === '中邮绵绵寿1号年金保险（分红型）') "
            "{ td1.innerText = '50%' td2.innerText = '124%' td3.innerText = '2009' }</script>"
        )

        def respond(request):
            if str(request.url) == POST_URL:
                return httpx.Response(200, text=index_html)
            if str(request.url).endswith('t20250814_9654.html'):
                return httpx.Response(200, text=notice_html)
            return httpx.Response(404)

        store = _MemoryStore([{'id': 14, 'name': POST}])
        storage = _MemoryStorage()
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            proc = PostDividendHistoryProcessor(store, storage, client)
            receipt = await proc.process(14, names=['中邮绵绵寿1号年金保险（分红型）'])
        self.assertEqual((receipt['status'], receipt['failures']), ('completed', []))
        detail_pub = next(p for p in store.published if p['queryName'] == '中邮绵绵寿1号年金保险（分红型）')
        self.assertEqual([(r['period_kind'], r['rates']['cash']['percent']) for r in detail_pub['rows']],
                         [('annual', '50'), ('five_year_average', '124')])
        self.assertIn(detail_pub['source']['storageKey'], storage.objects)
