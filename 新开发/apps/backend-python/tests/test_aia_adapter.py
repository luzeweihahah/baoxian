import json
import unittest
from html import unescape
from pathlib import Path

from baoxian_api.aia_adapter import AiaAdapter, LATEST_VERSION_NOTICE
from baoxian_api.company_gateway import CompanyHttpError
from baoxian_api.official_catalog import CatalogQuery, CatalogReader


class CatalogGateway:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []

    async def fetch_page(self, url, request=None):
        self.requests.append(json.loads(request['body']))
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        body = json.dumps(response, ensure_ascii=False) if isinstance(response, dict) else response
        content_type = 'application/json' if isinstance(response, dict) else 'text/html'
        return {'url': url, 'html': body, 'contentType': content_type}


def catalog_page(records=(), total=1, index=0):
    return {'success': 'true', 'product_publish': {'records': list(records), 'totalPage': total, 'index': index}}


class AiaAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_reported_record_total_prevents_false_not_found(self):
        from baoxian_api.product_catalog import ProductCatalog

        bad = catalog_page([], total=1)
        bad['product_publish']['total'] = 1
        adapter = AiaAdapter(CatalogGateway(bad, bad))
        products = [{'id': 1, 'name': '臻裕人生', 'salesStatus': 'on_sale'}]
        catalog = ProductCatalog(adapter, {'id': 1}, products)
        current = await catalog.query('在售', 0, 10, '臻裕人生', {1})
        legacy = await adapter.query_catalog({'id': 1}, products, sales_status='在售', page_size=10,
                                             keyword='臻裕人生')
        for reply in (current, legacy):
            self.assertEqual(reply['status'], 'failed')
            self.assertEqual(reply['notFoundProductIds'], [])

    async def test_full_walk_does_not_report_absence_when_record_total_is_short(self):
        from baoxian_api.product_catalog import ProductCatalog

        first = catalog_page([{'productName': '产品甲'}], total=2)
        second = catalog_page([{'productName': '产品乙'}], total=2, index=1)
        stopped = catalog_page([], total=0)
        for reply, count in [(first, 3), (second, 3), (stopped, 0)]:
            reply['product_publish']['total'] = str(count)
        adapter = AiaAdapter(CatalogGateway(first, second, stopped, first, second, stopped))
        products = [{'id': 1, 'name': '产品丙', 'salesStatus': 'on_sale'}]
        current = await ProductCatalog(adapter, {'id': 1}, products).resolve(page_size=2)
        legacy = await adapter.discover_documents({'id': 1}, products, page_size=2)
        for result in (current, legacy):
            self.assertTrue(any(f['code'] == 'terminal_count_mismatch' for f in result['pageFailures']))
            self.assertEqual(result['notFoundProductIds'], [])

    async def test_common_page_uses_site_protocol_and_keeps_attachment_evidence(self):
        row = {'productName': '友邦示例（分红型）', 'productStatus': '停售及其他',
               'productItem': 'terms/v1?download=1', 'productInstruction': None,
               'cashValueTable': {'id': 'unknown'}}
        response = catalog_page([row], total=2)
        gateway = CatalogGateway(response, catalog_page([row], total=2, index=1))
        adapter = AiaAdapter(gateway)
        on_sale, stopped = adapter.list_catalogs()
        self.assertEqual([(entry.label, entry.first_cursor, entry.supports_keyword)
                          for entry in (on_sale, stopped)], [('在售', 0, True), ('停售及其他', 0, True)])
        self.assertTrue(on_sale.url.endswith('/zaishouchanpin'))
        self.assertTrue(stopped.url.endswith('/tingshoujiqita'))
        reader = CatalogReader(adapter)
        first = await reader.read_page(CatalogQuery(stopped, page_size=10, keyword='友邦示例（'))
        last = await reader.read_page(CatalogQuery(stopped, first.next_cursor, 10, '友邦示例（'))
        self.assertEqual(gateway.requests, [
            {'like': '友邦示例（', 'status': '停售及其他', 'page': {'pageSize': 10, 'index': index}}
            for index in (0, 1)
        ])
        self.assertEqual((first.reported_pages, first.observed_count, first.observed_cursor), (2, 1, 0))
        self.assertEqual((first.next_cursor, last.next_cursor, first.keyword_mode), (1, None, 'server'))
        self.assertEqual(first.failures, ())
        self.assertEqual(last.failures, ())
        official, = first.rows
        self.assertEqual(official.ref, last.rows[0].ref)
        self.assertEqual(official.name, row['productName'])
        self.assertEqual(official.row_index, 0)
        self.assertEqual(official.source, first.source)
        self.assertEqual(json.loads(unescape(first.source.snapshot[5:-6])), response)
        self.assertEqual(official.version_status, 'current')
        self.assertEqual(official.version_evidence['sourcePageUrl'], stopped.url)
        self.assertIn('最新版本', official.version_evidence['sourceText'])
        clause, prospectus, rate, cash, follow_up = official.attachments
        self.assertEqual((follow_up.field, follow_up.status), ('followUpService', 'missing'))
        self.assertEqual((clause.field, clause.kind, clause.status, clause.raw),
                         ('productItem', 'clause', 'available', 'terms/v1?download=1'))
        self.assertEqual(clause.url, 'https://www.aia.com.cn/content/dam/cn/zh-cn/docs/public-disclosure/terms/v1.pdf?download=1')
        self.assertEqual((prospectus.status, rate.status, cash.status), ('empty', 'missing', 'invalid'))
        self.assertEqual(cash.raw, {'id': 'unknown'})
        self.assertEqual(clause.ref_for(official.ref).row, official.ref)

    async def test_common_page_replays_both_public_directory_samples(self):
        fixture = json.loads(Path(__file__).with_name('fixtures').joinpath('aia_catalog_sample.json').read_text(
            encoding='utf-8'))
        samples = fixture['responses']
        adapter = AiaAdapter(CatalogGateway(*(item['response'] for item in samples.values())))
        for entry in adapter.list_catalogs():
            with self.subTest(directory=entry.key):
                sample = samples[entry.key]
                page = await adapter.read_page(CatalogQuery(entry, page_size=fixture['pageSize']))
                self.assertEqual(page.failures, ())
                self.assertEqual(page.source.url, fixture['source'])
                self.assertEqual(page.observed_cursor, 0)
                self.assertEqual(page.reported_pages, sample['response']['product_publish']['totalPage'])
                row, = page.rows
                raw, = sample['response']['product_publish']['records']
                self.assertEqual(row.name, raw['productName'])
                self.assertEqual(row.version_evidence, {
                    'sourcePageUrl': sample['entryUrl'], 'sourceText': LATEST_VERSION_NOTICE,
                })
                attachments = {item.field: item for item in row.attachments}
                for field in ('productItem', 'productInstruction', 'ratesTable', 'cashValueTable'):
                    self.assertEqual(attachments[field].raw, raw[field])
                    self.assertEqual(attachments[field].status, 'available')
                    self.assertTrue(attachments[field].url.endswith(raw[field] + '.pdf'))
                follow_up = attachments['followUpService']
                self.assertEqual(follow_up.raw, raw['followUpService'])
                self.assertEqual(follow_up.source_category, '停售时间、停售原因及后续服务措施')
                self.assertEqual(follow_up.status, 'empty' if entry.key == '在售' else 'available')
                if entry.key == '停售':
                    self.assertTrue(follow_up.url.endswith('/停售公告 202606.pdf'))

    async def test_common_page_does_not_claim_an_unreported_response_cursor(self):
        response = catalog_page([{'productName': '在售样例'}])
        del response['product_publish']['index']
        adapter = AiaAdapter(CatalogGateway(response))
        entry, _ = adapter.list_catalogs()
        page = await adapter.read_page(CatalogQuery(entry))
        self.assertIsNone(page.observed_cursor)
        self.assertIsNone(page.next_cursor)
        self.assertEqual(page.failures, ())
        self.assertEqual(page.observed_count, 1)

    async def test_common_walk_keeps_readable_rows_and_blocks_incomplete_coverage(self):
        gateway = CatalogGateway(
            catalog_page([{'productName': '在售样例'}, {'raw': '缺少产品名'}], total=2),
            catalog_page([{'productName': '次页样例'}], total=2, index=1),
            CompanyHttpError(503),
        )
        result = await CatalogReader(AiaAdapter(gateway)).walk()
        self.assertFalse(result.complete)
        self.assertEqual([row.name for row in result.rows], ['在售样例', '次页样例'])
        self.assertEqual(result.coverage[0].observed_rows, 3)
        invalid, unavailable = result.failures
        self.assertEqual((invalid.code, invalid.cursor, invalid.details['rowIndexes']), ('invalid_response', 0, [1]))
        self.assertEqual((unavailable.code, unavailable.cursor, unavailable.details['httpStatus']), ('http_error', 0, 503))

    async def test_one_page_preserves_rows_scope_ambiguity_and_attachment_sources(self):
        name = '友邦示例（分红型）'
        matched_row = {'productName': name, 'productStatus': '停售及其他', 'productItem': 'terms/v1'}
        unmatched_row = {'productName': '友邦其他样例', 'cashValueTable': 'cash/b', 'extra': {'raw': 1}}
        products = [
            {'id': 1, 'name': name, 'salesStatus': 'on_sale'},
            {'id': 2, 'name': name, 'salesStatus': 'stopped'},
            {'id': 3, 'name': '友邦示例(分红型)', 'salesStatus': 'disabled'},
            {'id': 4, 'name': '未出现', 'salesStatus': 'off_sale'},
        ]
        gateway = CatalogGateway(catalog_page([matched_row, unmatched_row], total=2))
        receipt = await AiaAdapter(gateway).query_catalog(
            {'id': 11}, products, sales_status='停售', page_size=10, keyword='友邦示例（',
        )

        self.assertEqual(gateway.requests, [{'like': '友邦示例（', 'status': '停售及其他', 'page': {'pageSize': 10, 'index': 0}}])
        self.assertEqual(receipt['status'], 'partial')
        self.assertEqual(receipt['queryScope'], {
            'companyId': 11, 'salesStatus': '停售', 'requestStatus': '停售及其他',
            'pageIndex': 0, 'pageSize': 10, 'keyword': '友邦示例（', 'productIds': [2],
        })
        self.assertTrue(receipt['entryUrl'].endswith('/tingshoujiqita'))
        self.assertEqual(receipt['nextPageIndex'], 1)
        self.assertEqual(receipt['totalPages'], 2)
        self.assertEqual(receipt['rows'], [matched_row, unmatched_row])
        self.assertEqual(receipt['unmatchedRows'], [unmatched_row])
        self.assertEqual(receipt['matchedProductIds'], [2, 3])
        self.assertEqual(receipt['unsearchedProductIds'], [1, 4])
        self.assertEqual(receipt['notFoundProductIds'], [])
        matching, unmatched = receipt['candidates']
        self.assertEqual((matching['productIds'], matching['matchStatus']), ([2, 3], 'ambiguous'))
        self.assertEqual((unmatched['productIds'], unmatched['matchStatus']), ([], 'unmatched'))
        self.assertEqual({key: value for key, value in matching['sourceRef'].items() if key != 'rowKey'}, {
            'entryUrl': receipt['entryUrl'], 'requestStatus': '停售及其他', 'keyword': '友邦示例（',
            'pageSize': 10, 'pageIndex': 0, 'rowIndex': 0, 'field': 'productItem',
        })
        self.assertEqual(unmatched['sourceRef']['rowIndex'], 1)
        self.assertEqual(matching['sourcePageUrl'], receipt['sourcePageUrl'])
        self.assertEqual(matching['versionStatus'], 'current')
        self.assertEqual(matching['versionEvidence']['sourcePageUrl'], receipt['entryUrl'])
        self.assertIn('最新版本', matching['versionEvidence']['sourceText'])

    async def test_keyword_limits_failure_and_complete_coverage(self):
        products = [
            {'id': 1, 'name': 'alpha', 'salesStatus': 'off_sale'},
            {'id': 2, 'name': 'beta', 'salesStatus': 'off_sale'},
            {'id': 3, 'name': 'alpha', 'salesStatus': 'on_sale'},
        ]
        other_row = {'productName': '官网其他产品', 'productItem': 'terms/other'}
        gateway = CatalogGateway(TimeoutError('目录请求超时'), catalog_page(total=0),
                                 catalog_page([other_row]), catalog_page(total=0))
        adapter = AiaAdapter(gateway)

        failed = await adapter.query_catalog({}, products, sales_status='停售', keyword='alpha')
        self.assertEqual(failed['status'], 'failed')
        self.assertEqual(failed['queryScope']['productIds'], [1])
        self.assertEqual(failed['failure']['queryScope'], failed['queryScope'])
        self.assertEqual(failed['failure']['productIds'], [1])
        self.assertEqual(failed['unsearchedProductIds'], [2, 3])
        self.assertEqual(failed['notFoundProductIds'], [])

        complete = await adapter.query_catalog({}, products, sales_status='停售', keyword='alpha')
        self.assertEqual(complete['status'], 'complete')
        self.assertEqual(complete['queryScope']['productIds'], [1])
        self.assertEqual(complete['notFoundProductIds'], [1])
        self.assertEqual(complete['unsearchedProductIds'], [2, 3])

        exploratory = await adapter.query_catalog({}, products, sales_status='停售', keyword='其他')
        self.assertEqual(exploratory['queryScope']['productIds'], [])
        self.assertEqual(exploratory['rows'], [other_row])
        self.assertEqual(exploratory['unmatchedRows'], [other_row])
        self.assertEqual(exploratory['candidates'][0]['matchStatus'], 'unmatched')
        self.assertEqual(exploratory['notFoundProductIds'], [])

        whole = await adapter.query_catalog({}, products, sales_status='停售')
        self.assertEqual(whole['queryScope']['productIds'], [1, 2])
        self.assertEqual(whole['notFoundProductIds'], [1, 2])

    async def test_failure_unsearched_and_completed_no_match_have_distinct_receipts(self):
        gateway = CatalogGateway(
            CompanyHttpError(503), '<html>目录不可用</html>', catalog_page(total=0),
            catalog_page([{'productName': '另一产品'}], total=2, index=1),
        )
        adapter = AiaAdapter(gateway)
        products = [{'id': 1, 'name': '未出现', 'salesStatus': 'stopped'}]
        unsearched = await adapter.query_catalog({}, products, sales_status='在售')
        self.assertEqual(unsearched['status'], 'unsearched')
        self.assertEqual(unsearched['unsearchedProductIds'], [1])
        self.assertEqual(gateway.requests, [])
        http_error = await adapter.query_catalog({}, products, sales_status='停售')
        self.assertEqual(http_error['status'], 'failed')
        self.assertEqual(http_error['failure']['code'], 'http_error')
        self.assertEqual(http_error['failure']['httpStatus'], 503)
        invalid = await adapter.query_catalog({}, products, sales_status='停售')
        self.assertEqual(invalid['status'], 'failed')
        self.assertEqual(invalid['failure']['code'], 'invalid_response')
        self.assertEqual(invalid['contentType'], 'text/html')
        complete = await adapter.query_catalog({}, products, sales_status='停售')
        self.assertEqual(complete['status'], 'complete')
        self.assertEqual(complete['notFoundProductIds'], [1])
        tail = await adapter.query_catalog({}, products, sales_status='停售', page_index=1)
        self.assertEqual(tail['status'], 'partial')
        self.assertEqual(tail['notFoundProductIds'], [])
        self.assertIsNone(tail['nextPageIndex'])

    async def test_missing_or_inconsistent_pagination_cannot_prove_no_match(self):
        missing_total = {'success': True, 'product_publish': {'records': []}}
        gateway = CatalogGateway(missing_total, catalog_page(total=1, index=2), catalog_page(total=2))
        adapter = AiaAdapter(gateway)
        products = [{'id': 1, 'name': '未出现', 'salesStatus': 'on_sale'}]
        for expected in ('invalid_response', 'invalid_response', 'incomplete_page'):
            with self.subTest(expected=expected):
                receipt = await adapter.query_catalog({}, products, sales_status='在售')
                self.assertEqual(receipt['status'], 'failed')
                self.assertEqual(receipt['failure']['code'], expected)
                self.assertEqual(receipt['notFoundProductIds'], [])

    async def test_invalid_row_preserves_readable_candidates_without_proving_no_match(self):
        row = {'productName': '样例保险', 'productItem': 'terms/a'}
        invalid_row = {'raw': '官网行缺少产品名'}
        gateway = CatalogGateway(catalog_page([row, invalid_row]), catalog_page([row, invalid_row]))
        adapter = AiaAdapter(gateway)
        products = [
            {'id': 1, 'name': '样例保险', 'salesStatus': 'on_sale'},
            {'id': 2, 'name': '未出现', 'salesStatus': 'on_sale'},
        ]

        receipt = await adapter.query_catalog({}, products, sales_status='在售')
        self.assertEqual(receipt['rows'], [row, invalid_row])
        self.assertEqual(receipt['unmatchedRows'], [invalid_row])
        self.assertEqual(receipt['failure']['code'], 'invalid_response')
        self.assertEqual(receipt['failure']['rowIndexes'], [1])
        self.assertEqual(receipt['notFoundProductIds'], [])
        self.assertEqual([item['productIds'] for item in receipt['candidates']], [[1]])

        legacy = await adapter.discover_documents({}, products)
        self.assertEqual(legacy['notFoundProductIds'], [])
        self.assertEqual([item['productIds'] for item in legacy['candidates']], [[1]])
        self.assertEqual(legacy['pageFailures'][0]['productIds'], [1, 2])

    async def test_signed_request_maps_four_documents_and_preserves_scope(self):
        requests = []
        class Gateway:
            async def fetch_page(self, url, request=None):
                requests.append(request)
                status = json.loads(request['body'])['status']
                records = [
                    {'productName': '示例终身寿险（分红型）', 'productStatus': '在售', 'productItem': 'terms/a', 'productInstruction': 'intro/a', 'ratesTable': 'prem/a', 'cashValueTable': 'cash/a'},
                    {'productName': '示例终身寿险B款（分红型）', 'productStatus': '在售', 'productItem': 'terms/b'},
                ] if status == '在售' else []
                body = {'success': True, 'product_publish': {'totalPage': 1, 'records': records}}
                return {'url': url, 'contentType': 'application/json', 'html': json.dumps(body, ensure_ascii=False)}
        result = await AiaAdapter(Gateway(), request_id_factory=lambda: '00000000-0000-4000-8000-000000000000').discover_documents({'id': 1, 'name': '友邦', 'officialSiteUrl': 'https://www.aia.com.cn'}, [{'id': 11, 'name': '示例终身寿险（分红型）', 'salesStatus': 'on_sale'}, {'id': 12, 'name': '历史产品', 'salesStatus': 'stopped'}])
        self.assertEqual(requests[0]['headers']['x-crp-sign'], '43C338110A122C2A39FA45B1A909D974')
        self.assertEqual(json.loads(requests[0]['body'])['page'], {'pageSize': 100, 'index': 0})
        self.assertEqual({item['type'] for item in result['candidates']}, {'clause','prospectus','rate_table','cash_value_table'})
        self.assertTrue(all(item['productIds'] == [11] and item['snapshotKind'] == 'api_response' and item['downloadUrl'].endswith('.pdf') for item in result['candidates']))
        self.assertEqual(result['searchedProductIds'], [11, 12])
        self.assertEqual(result['notFoundProductIds'], [12])
        self.assertEqual(result['unsearchedProductIds'], [])
        self.assertEqual(result['pageFailures'], [])

    async def test_on_sale_disclosure_requires_filing_for_same_name_stopped_product(self):
        name = '友邦传世颐年养老年金保险（分红型）'
        class Gateway:
            async def fetch_page(self, url, request=None):
                status = json.loads(request['body'])['status']
                body = {'success': True, 'product_publish': {'totalPage': 1, 'records': [
                    {'productName': name, 'productStatus': '在售', 'productItem': 'terms/current'}
                ] if status == '在售' else []}}
                return {'url': url, 'contentType': 'application/json', 'html': json.dumps(body, ensure_ascii=False)}

        result = await AiaAdapter(Gateway()).discover_documents(
            {'id': 1, 'name': '友邦', 'officialSiteUrl': 'https://www.aia.com.cn'},
            [
                {'id': 24942, 'name': name, 'salesStatus': 'on_sale'},
                {'id': 25851, 'name': name, 'salesStatus': 'stopped'},
            ],
        )

        candidate, = result['candidates']
        self.assertEqual(candidate['productIds'], [24942, 25851])
        self.assertEqual(candidate['matchStatus'], 'ambiguous')
        self.assertEqual(result['notFoundProductIds'], [])

    async def test_same_name_disclosures_in_both_directories_are_pending_without_codes(self):
        name = '友邦传世颐年养老年金保险（分红型）'
        requests = []
        class Gateway:
            async def fetch_page(self, url, request=None):
                status = json.loads(request['body'])['status']
                requests.append(status)
                records = [
                    {'productName': name, 'productStatus': '在售', 'productItem': 'terms/current'}
                ] if status == '在售' else [
                    {'productName': name, 'productStatus': '停售', 'productItem': 'terms/stopped-a'},
                    {'productName': name, 'productStatus': '停售', 'productItem': 'terms/stopped-b'},
                ]
                body = {'success': True, 'product_publish': {'totalPage': 1, 'records': records}}
                return {'url': url, 'contentType': 'application/json', 'html': json.dumps(body, ensure_ascii=False)}

        result = await AiaAdapter(Gateway()).discover_documents(
            {'id': 1, 'name': '友邦', 'officialSiteUrl': 'https://www.aia.com.cn'},
            [
                {'id': 24942, 'name': name, 'salesStatus': 'on_sale'},
                {'id': 25851, 'name': name, 'salesStatus': 'stopped'},
            ],
        )

        self.assertEqual(requests, ['在售', '停售及其他'])
        self.assertEqual([candidate['productIds'] for candidate in result['candidates']], [[24942, 25851]] * 3)
        self.assertTrue(all(candidate['matchStatus'] == 'ambiguous' for candidate in result['candidates']))

    async def test_completed_directory_without_product_is_not_a_fetch_failure(self):
        class Gateway:
            async def fetch_page(self, url, request=None):
                body = {'success': True, 'product_publish': {'totalPage': 1, 'records': []}}
                return {'url': url, 'contentType': 'application/json', 'html': json.dumps(body)}

        result = await AiaAdapter(Gateway()).discover_documents(
            {'id': 1, 'name': '友邦', 'officialSiteUrl': 'https://www.aia.com.cn'},
            [{'id': 14, 'name': '目录没有的产品', 'salesStatus': 'on_sale'}],
        )

        self.assertEqual(result['notFoundProductIds'], [14])
        self.assertEqual(result['pageFailures'], [])

    async def test_page_failure_blocks_negative_coverage_for_both_sales_statuses(self):
        class Gateway:
            async def fetch_page(self, url, request=None):
                status = json.loads(request['body'])['status']
                if status == '停售及其他':
                    raise RuntimeError('停售目录不可用')
                body = {'success': True, 'product_publish': {'totalPage': 1, 'records': []}}
                return {'url': url, 'contentType': 'application/json', 'html': json.dumps(body)}

        result = await AiaAdapter(Gateway()).discover_documents({'id': 1}, [
            {'id': 10, 'name': '在售产品', 'salesStatus': 'on_sale'},
            {'id': 20, 'name': '停售产品', 'salesStatus': 'stopped'},
        ])

        self.assertEqual(result['searchedProductIds'], [10, 20])
        self.assertEqual(result['notFoundProductIds'], [])
        self.assertEqual(result['pageFailures'][0]['productIds'], [10, 20])

    async def test_directory_page_totals_must_agree_with_the_first_page(self):
        products = [
            {'id': 10, 'name': '在售产品', 'salesStatus': 'on_sale'},
            {'id': 11, 'name': '在售未命中', 'salesStatus': 'on_sale'},
            {'id': 20, 'name': '停售产品甲', 'salesStatus': 'stopped'},
            {'id': 21, 'name': '停售产品乙', 'salesStatus': 'off_sale'},
            {'id': 22, 'name': '停售未命中', 'salesStatus': 'disabled'},
        ]
        for first_total, next_total in ((3, 2), (3, 1), (2, 3), (2, 2)):
            with self.subTest(first_total=first_total, next_total=next_total):
                gateway = CatalogGateway(
                    catalog_page([{'productName': '在售产品', 'productItem': 'terms/on-sale'}]),
                    catalog_page([{'productName': '停售产品甲', 'productItem': 'terms/a'}], total=first_total),
                    catalog_page([{'productName': '停售产品乙', 'productItem': 'terms/b'}], total=next_total, index=1),
                )
                result = await AiaAdapter(gateway).discover_documents({'id': 1}, products)

                self.assertEqual([item['productIds'] for item in result['candidates']], [[10], [20], [21]])
                self.assertEqual([(req['status'], req['page']['index']) for req in gateway.requests],
                                 [('在售', 0), ('停售及其他', 0), ('停售及其他', 1)])
                if first_total == next_total:
                    self.assertEqual(result['notFoundProductIds'], [11, 22])
                    self.assertEqual(result['pageFailures'], [])
                else:
                    self.assertEqual(result['notFoundProductIds'], [])
                    failure, = result['pageFailures']
                    self.assertEqual(failure['code'], 'pagination_mismatch')
                    self.assertEqual(failure['productIds'], [10, 11, 20, 21, 22])
                    self.assertEqual(failure['queryScope']['pageIndex'], 1)
                    self.assertEqual(failure['expectedTotalPages'], first_total)
                    self.assertEqual(failure['actualTotalPages'], next_total)

    async def test_unknown_products_are_included_when_both_directories_fail(self):
        class Gateway:
            async def fetch_page(self, url, request=None):
                raise RuntimeError('目录不可用')

        result = await AiaAdapter(Gateway()).discover_documents({'id': 1}, [
            {'id': 10, 'name': '在售产品', 'salesStatus': 'on_sale'},
            {'id': 20, 'name': '未知产品', 'salesStatus': 'unknown'},
        ])

        self.assertEqual(result['searchedProductIds'], [])
        self.assertEqual(result['notFoundProductIds'], [])
        self.assertEqual(result['unsearchedProductIds'], [])
        self.assertEqual([failure['productIds'] for failure in result['pageFailures']], [[10, 20], [10, 20]])
