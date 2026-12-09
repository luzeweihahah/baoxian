import hashlib
import json
import os
import tempfile
import threading
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote
from uuid import uuid4
from unittest.mock import AsyncMock, Mock, patch


def _aia_company(company_id):
    return {'id': company_id, 'name': '友邦人寿保险有限公司', 'officialSiteUrl': 'https://www.aia.com.cn'}


def _catalog_page(rows, total=1):
    return {'html': json.dumps({'success': True, 'product_publish': {'records': rows, 'totalPage': total}})}


def _tools(tools):
    return {tool['schema']['name']: tool['handler'] for tool in tools}


class UpstreamRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_changed_terms_block_row_in_either_acquisition_order_and_on_retry(self):
        from baoxian_api.agent_runtime.upstream import ProductScope
        from baoxian_api.company_worker import CompanyDocumentProcessor
        from baoxian_api.document_ingestion import DocumentIngestionService

        company = _aia_company(42)
        code = '友邦人寿[2026]年金保险011号'
        selected = {'id': 7, 'companyId': 42, 'name': '备案产品', 'salesStatus': 'on_sale',
                    'filingEvidence': [{'filing': {'status': 'verified', 'normalized': code}}]}
        products = Mock(list=Mock(return_value=[selected]))

        async def fetch(url, request):
            rows = [{'productName': selected['name'], 'productItem': '/terms.pdf', 'ratesTable': '/rates.pdf'}]
            return _catalog_page(rows if json.loads(request['body'])['status'] == '在售' else [], total=1)

        for order in (('clause', 'rate_table'), ('rate_table', 'clause')):
            with self.subTest(order=order):
                old = b'%PDF-original'
                gateway = Mock(fetch_page=AsyncMock(side_effect=fetch), fetch_pdf=AsyncMock(return_value={
                    'ok': True, 'body': old, 'finalUrl': 'https://www.aia.com.cn/terms.pdf',
                }))
                storage = Mock(put=AsyncMock())
                download = AsyncMock(return_value={
                    'ok': True, 'body': b'%PDF-changed', 'contentType': 'application/pdf',
                })
                ingestion = DocumentIngestionService('mysql://localhost/test', 'mysql://localhost/test', storage, download)
                ingestion._find_document = Mock(return_value={
                    'id': 45, 'source_url': None, 'link_status': 'current',
                })
                ingestion._record_failure = Mock(return_value=11)
                ingestion._snapshot = Mock(return_value=51)
                ingestion._link_existing = Mock(return_value='current')
                review = Mock(record_document_attribution=Mock(return_value={'id': 71, 'payload': {'sourceId': None}}))
                processor = CompanyDocumentProcessor('mysql://localhost/test', None, ingestion, review)
                processor._record_changed_row = Mock(return_value=[])

                def model(goal, system, config, task_id, tools):
                    handlers = _tools(tools)
                    query = handlers['query_product_catalog']({'sales_status': '在售'})
                    self.assertIn('candidates', query, query)
                    ids = {item['type']: item['candidateId'] for item in query['candidates']}
                    results = [handlers['acquire_product_document']({'candidate_id': ids[kind]})
                               for kind in (*order, order[0])]
                    self.assertEqual([result.get('reason') for result in results], ['identity_changed'] * 3)
                    for result in results:
                        self.assertEqual(result['attributionStatus'], 'pending')
                        self.assertEqual(result['candidate']['matchStatus'], 'ambiguous')
                        self.assertEqual(result['matchEvidence']['actualSha256'],
                                         hashlib.sha256(b'%PDF-changed').hexdigest())
                    return {'status': 'completed'}

                with patch.object(processor, '_owned_product_ids', AsyncMock(return_value={7}), create=True), patch(
                    'baoxian_api.official_identity.inspect_terms_pdf', return_value={
                        'status': 'homepage_only', 'normalized': code, 'homepage': {'sha256': hashlib.sha256(old).hexdigest()},
                    },
                ):
                    result = await self._product_turn(ProductScope(company, (7,)), products, gateway, processor, model)
                self.assertEqual(len(result['delivery']['pendingAttribution']), 3)
                storage.put.assert_not_awaited()
                self.assertEqual([call.args[0] for call in download.await_args_list],
                                 ['https://www.aia.com.cn/terms.pdf'])

    async def _product_turn(self, scope, products, gateway, processor, model, association=None):
        from baoxian_api.agent_runtime.upstream import ProductServices, run_upstream
        from baoxian_api.aia_adapter import AiaAdapter

        products.list_catalog_products.side_effect = lambda company_id: products.list(company_id=company_id)
        if isinstance(processor, Mock):
            processor.record_catalog_outcomes = AsyncMock()
        with tempfile.TemporaryDirectory() as directory, patch(
            'baoxian_api.agent_runtime.upstream.run_hermes', side_effect=model,
        ):
            return await run_upstream(
                '获取友邦产品资料', scope=scope, task_id='product-probe', provider_config={},
                output_dir=Path(directory) / 'task', company_service=Mock(list=Mock(return_value=[scope.company])),
                product_services=ProductServices(products, association or Mock(), AiaAdapter(gateway), processor, Mock()),
            )

    async def test_catalog_tool_reports_typed_attachment_failure_and_rechecks_current_company(self):
        from baoxian_api.agent_runtime.upstream import ProductScope

        company = _aia_company(42)
        selected = {'id': 7, 'companyId': 42, 'name': '友邦测试产品', 'salesStatus': 'on_sale'}
        owned = [selected]
        products = Mock(list=Mock(side_effect=lambda **kwargs: list(owned)))
        raw = {'path': ['unreadable']}
        gateway = Mock(fetch_page=AsyncMock(return_value=_catalog_page([
            {'productName': selected['name'], 'productItem': '/terms.pdf', 'ratesTable': raw},
        ])))
        processor = Mock(acquire_candidate=AsyncMock())

        def model(goal, system, config, task_id, tools):
            handlers = _tools(tools)
            receipt = handlers['query_product_catalog']({'sales_status': '在售'})
            failed, = receipt['attachmentFailures']
            self.assertEqual((failed['status'], failed['type'], failed['raw'], failed['productIds']),
                             ('search_failed', 'rate_table', raw, [7]))
            candidate, = receipt['candidates']
            owned.clear()
            acquisition = handlers['acquire_product_document']({'candidate_id': candidate['candidateId']})
            self.assertEqual(acquisition['status'], 'out_of_scope')
            receipt = handlers['query_product_catalog']({'sales_status': '在售'})
            self.assertEqual(receipt['outOfScopeProductIds'], [7])
            return {'status': 'completed'}

        result = await self._product_turn(ProductScope(company, (7,)), products, gateway, processor, model)
        audit, = result['delivery']['attachmentFailures']
        self.assertEqual(audit['sourceRef']['field'], 'ratesTable')
        processor.acquire_candidate.assert_not_awaited()
        gateway.fetch_page.assert_awaited_once()

    async def test_cross_scope_identity_conflict_enters_pending_without_outside_status(self):
        from baoxian_api.agent_runtime.upstream import ProductScope
        from baoxian_api.company_worker import CompanyDocumentProcessor

        company = _aia_company(42)
        selected = {'id': 7, 'companyId': 42, 'name': '同名产品', 'salesStatus': 'on_sale'}
        products = Mock(list=Mock(side_effect=lambda company_id, product_id=None: [selected] if product_id else [
            selected, {**selected, 'id': 8, 'name': '原名', 'salesStatus': 'off_sale',
                       'confirmedName': '同名产品', 'confirmedSalesStatus': 'on_sale'},
            {**selected, 'id': 9, 'salesStatus': 'off_sale'},
            {**selected, 'id': 10, 'name': '其他产品'},
        ]))
        gateway = Mock(fetch_page=AsyncMock(return_value=_catalog_page([
            {'productName': '同名产品', 'productItem': '/terms.pdf'},
            {'productName': '其他产品', 'productItem': '/outside.pdf'},
        ])))
        ingestion = Mock(ingest_candidate=AsyncMock(return_value={
            'status': 'stored', 'documentId': 51, 'sourceId': 61,
        }), mark_attribution_pending=AsyncMock())
        review = Mock(record_document_attribution=Mock(return_value={'id': 71, 'payload': {'sourceId': 61}}))
        processor = CompanyDocumentProcessor('mysql://localhost/test', None, ingestion, review)
        processor._owned_product_ids = AsyncMock(return_value={7})
        processor.tasks = Mock(get=Mock(return_value={
            'status': 'running', 'type': 'company_documents',
            'scope': {'company': company, 'products': [selected]}, 'config': {},
        }))

        def model(goal, system, config, task_id, tools):
            handlers = _tools(tools)
            result = handlers['query_product_catalog']({'sales_status': '在售'})
            candidate, outside = result['candidates']
            self.assertEqual(candidate['matchStatus'], 'provisional')
            self.assertEqual(candidate['productIds'], [7])
            self.assertEqual(candidate['identityCandidateProductIds'], [7, 8, 9])
            self.assertEqual(outside['matchStatus'], 'unmatched')
            self.assertEqual(result['matchedProductIds'], [7])
            handlers['acquire_product_document']({'candidate_id': candidate['candidateId']})
            return {'status': 'completed'}

        result = await self._product_turn(ProductScope(company, (7,), crawl_task_id=81),
                                          products, gateway, processor, model)
        pending, = result['delivery']['pendingAttribution']
        self.assertEqual((pending['reviewItemId'], pending['reviewSourceId']), (71, 61))
        evidence = review.record_document_attribution.call_args.args[1]
        self.assertEqual(evidence['identityCandidateProductIds'], [7, 8, 9])
        self.assertEqual(evidence['matchEvidence']['reason'], 'filing_evidence_incomplete')
        self.assertIsNone(ingestion.ingest_candidate.call_args.kwargs['product_id'])
        self.assertCountEqual(
            [call.args for call in ingestion.mark_attribution_pending.await_args_list],
            [(7, kind, 81, '协会或官网备案证据不完整')
             for kind in ('clause', 'rate_table', 'cash_value_table', 'prospectus')],
        )

    async def test_worker_and_hermes_use_same_exact_filing_before_acquiring(self):
        from baoxian_api.agent_runtime.upstream import ProductScope
        from baoxian_api.aia_adapter import AiaAdapter
        from baoxian_api.company_worker import CompanyDocumentProcessor

        company = _aia_company(42)
        name = '同名备案产品'
        codes = ('友邦人寿[2026]年金保险011号', '友邦人寿[2026]年金保险012号')
        records = [{'id': product_id, 'name': name, 'salesStatus': status, 'filingEvidence': [
            {'termsno': f'T{product_id}', 'filing': {'status': 'verified', 'normalized': code}},
        ]} for product_id, status, code in zip((7, 8), ('on_sale', 'stopped'), codes)]
        products = Mock(list=Mock(side_effect=lambda company_id, product_id=None: [
            item for item in records if product_id in (None, item['id'])
        ]))

        async def fetch(url, request):
            on_sale = json.loads(request['body'])['status'] == '在售'
            suffix = 'on' if on_sale else 'off'
            return _catalog_page([{'productName': name, 'productItem': f'/{suffix}.pdf',
                                   'ratesTable': f'/rate-{suffix}.pdf'}])

        async def terms(url):
            return {'ok': True, 'body': url.encode(), 'finalUrl': url}

        def first_page(_, url):
            return {'status': 'homepage_only', 'normalized': codes[int(url.endswith('/on.pdf'))],
                    'homepage': {'source_url': url, 'page': 1, 'sha256': hashlib.sha256(url.encode()).hexdigest()}}

        gateway = Mock(fetch_page=AsyncMock(side_effect=fetch), fetch_pdf=AsyncMock(side_effect=terms))
        async def download_terms(url, **kwargs):
            return await terms(url)

        ingestion = Mock(ingest_candidate=AsyncMock(return_value={'status': 'stored', 'documentId': 51, 'sourceId': 61}),
                         download_candidate=AsyncMock(side_effect=download_terms), mark_not_found=AsyncMock())
        adapter = AiaAdapter(gateway)
        processor = CompanyDocumentProcessor('mysql://localhost/test', adapter, ingestion, Mock())
        processor._owned_product_ids = AsyncMock(return_value={7})
        captured = {}

        def model(goal, system, config, task_id, tools):
            handlers = _tools(tools)
            for sale_status in ('在售', '停售'):
                receipt = handlers['query_product_catalog']({'sales_status': sale_status})
                candidate = next(item for item in receipt['candidates'] if item['type'] == 'rate_table')
                captured[sale_status] = handlers['acquire_product_document']({'candidate_id': candidate['candidateId']})
            return {'status': 'completed'}

        with patch('baoxian_api.company_worker.list_company_catalog_products', return_value=records), patch(
            'baoxian_api.official_identity.inspect_terms_pdf', side_effect=first_page,
        ):
            result = await processor._discover_documents(company, [records[0]])
            await self._product_turn(ProductScope(company, (7,)), products, gateway, processor, model)

        clause, rate = result['candidates']
        self.assertEqual([clause['productIds'], rate['productIds']], [[7], [7]])
        self.assertEqual(captured['在售']['status'], 'out_of_scope')
        self.assertEqual(captured['停售']['candidate']['matchEvidence']['reason'], rate['matchEvidence']['reason'])
        self.assertEqual(captured['停售']['candidate']['matchEvidence']['association'], rate['matchEvidence']['association'])
        self.assertEqual(captured['停售']['linkedProductIds'], [7])
        from baoxian_api.official_identity import row_terms_proof
        self.assertEqual(row_terms_proof(rate)[0], rate['sourceRef']['officialRowKey'])
        ingestion.ingest_candidate.assert_awaited_once()

    async def test_bound_task_blocks_network_queries_and_download_when_invalid(self):
        from baoxian_api.agent_runtime.upstream import ProductScope
        from baoxian_api.company_worker import CompanyDocumentProcessor

        company = _aia_company(42)
        product = {'id': 7, 'companyId': 42, 'name': '同名产品', 'salesStatus': 'on_sale'}
        products = Mock(list=Mock(return_value=[product]))
        gateway = Mock(fetch_page=AsyncMock(return_value=_catalog_page([
            {'productName': product['name'], 'productItem': '/terms.pdf'},
        ])))
        association = Mock(read_page=AsyncMock())
        ingestion = Mock(ingest_candidate=AsyncMock())
        processor = CompanyDocumentProcessor('mysql://localhost/test', None, ingestion, Mock())
        valid = {'status': 'running', 'type': 'company_documents', 'scope': {'company': company, 'products': [product]}}
        processor.tasks = Mock(get=Mock(return_value=valid))

        def model(goal, system, config, task_id, tools):
            handlers = _tools(tools)
            query = handlers['query_product_catalog']
            association_page = handlers['read_association_index']
            receipt = query({'sales_status': '在售'})
            self.assertIn('candidates', receipt, receipt)
            candidate_id = receipt['candidates'][0]['candidateId']
            for invalid, reason in [
                ({**valid, 'status': 'cancelled'}, 'crawl_task_cancelled'),
                ({**valid, 'type': 'association_index'}, 'acquisition_requires_company_documents_task'),
                ({**valid, 'scope': {**valid['scope'], 'company': {'id': 6}}}, 'acquisition_company_outside_task_scope'),
                ({**valid, 'scope': {**valid['scope'], 'products': [{'id': 18}]}}, 'acquisition_products_outside_task_scope'),
            ]:
                processor.tasks.get.return_value = invalid
                for call, arguments in [
                    (query, {'sales_status': '在售'}), (association_page, {'category': 'life'}),
                    (handlers['acquire_product_document'], {'candidate_id': candidate_id}),
                ]:
                    rejected = call(arguments)
                    self.assertEqual(rejected.get('message', rejected.get('reason')), reason)
                    self.assertEqual(rejected['status'], 'cancelled' if reason == 'crawl_task_cancelled' else 'failed')
            return {'status': 'completed'}

        await self._product_turn(ProductScope(company, (7,), ('life',), 81),
                                 products, gateway, processor, model, association=association)
        gateway.fetch_page.assert_awaited_once()
        association.read_page.assert_not_awaited()
        ingestion.ingest_candidate.assert_not_awaited()

    async def test_keyword_coverage_uses_actual_query_scope_for_failure_and_partial_page(self):
        from baoxian_api.agent_runtime.upstream import ProductScope

        company = _aia_company(42)
        records = [
            {'id': product_id, 'companyId': 42, 'name': name, 'salesStatus': 'off_sale'}
            for product_id, name in enumerate(('alpha', 'beta', 'gamma', 'delta'), start=7)
        ]
        products = Mock(list=Mock(side_effect=lambda company_id, product_id=None: [
            item for item in records if product_id in (None, item['id'])
        ]))
        gateway = Mock(fetch_page=AsyncMock(side_effect=[
            TimeoutError('受控请求超时'),
            _catalog_page([{'productName': 'beta'}, {'productName': '官网独有'}], total=2),
        ]))

        def model(goal, system, config, task_id, tools):
            query = _tools(tools)['query_product_catalog']
            failed = query({'sales_status': '停售', 'keyword': 'alpha'})
            partial = query({'sales_status': '停售', 'keyword': 'gamma'})
            self.assertEqual(failed['failure']['productIds'], [7])
            self.assertEqual(failed['failure']['queryScope']['productIds'], [7])
            self.assertEqual(partial['queryScope']['productIds'], [9])
            self.assertEqual(partial['nextPageIndex'], 1)
            self.assertEqual(partial['unmatchedRows'], [{'productName': '官网独有'}])
            return {'status': 'completed'}

        result = await self._product_turn(ProductScope(company, (7, 8, 9, 10)),
                                          products, gateway, Mock(), model)
        self.assertEqual(result['delivery']['catalogGaps'], [
            {'productId': 7, 'status': 'query_failed'}, {'productId': 8, 'status': 'unsearched'},
            {'productId': 9, 'status': 'partial'}, {'productId': 10, 'status': 'unsearched'},
        ])

    async def test_additional_page_with_different_total_invalidates_negative_coverage(self):
        from baoxian_api.agent_runtime.upstream import ProductScope

        company = _aia_company(42)
        records = [
            {'id': product_id, 'companyId': 42, 'name': name, 'salesStatus': 'off_sale'}
            for product_id, name in enumerate(('alpha', 'alpha plus', 'beta', 'gamma'), start=7)
        ]
        products = Mock(list=Mock(side_effect=lambda company_id, product_id=None: [
            item for item in records if product_id in (None, item['id'])
        ]))
        unrelated_row = {'productName': '官网独有'}
        matching_row = {'productName': 'alpha plus', 'productItem': '/terms.pdf'}
        gateway = Mock(fetch_page=AsyncMock(side_effect=[
            _catalog_page([unrelated_row], total=1),
            _catalog_page([unrelated_row, matching_row], total=2),
            _catalog_page([unrelated_row], total=1),
            _catalog_page([unrelated_row], total=1),
            _catalog_page([unrelated_row], total=1),
        ]))
        processor = Mock(acquire_candidate=AsyncMock(return_value={
            'status': 'stored', 'attributionStatus': 'linked', 'linkedProductIds': [8],
        }))

        def model(goal, system, config, task_id, tools):
            handlers = _tools(tools)
            query = handlers['query_product_catalog']
            alpha = {'sales_status': '停售', 'keyword': 'alpha'}
            first = query(alpha)
            extra = query({**alpha, 'page_index': 1})
            self.assertEqual((first['status'], first['totalPages']), ('complete', 1))
            self.assertEqual((extra['status'], extra['totalPages']), ('partial', 2))
            candidate, = extra['candidates']
            handlers['acquire_product_document']({'candidate_id': candidate['candidateId']})
            query({'sales_status': '停售', 'keyword': 'beta'})
            return {'status': 'completed'}

        result = await self._product_turn(ProductScope(company, (7, 8, 9, 10)),
                                          products, gateway, processor, model)
        delivery = result['delivery']
        self.assertEqual(delivery['catalogGaps'], [
            {'productId': 7, 'status': 'query_failed'}, {'productId': 9, 'status': 'partial'},
            {'productId': 10, 'status': 'unsearched'},
        ])
        conflict, = delivery['catalogPaginationConflicts']
        self.assertEqual(conflict['code'], 'pagination_mismatch')
        self.assertEqual((conflict['expectedTotalPages'], conflict['actualTotalPages']), (1, 2))
        self.assertEqual(conflict['queryScope'], delivery['catalogQueries'][1]['queryScope'])
        self.assertEqual(conflict['productIds'], [7, 8])
        self.assertEqual(delivery['catalogQueries'][1]['rows'], [unrelated_row, matching_row])
        acquisition, = delivery['acquisitions']
        self.assertEqual(acquisition['candidate']['productIds'], [8])
        self.assertEqual(acquisition['candidate']['matchEvidence']['reason'], 'catalog_row_unconfirmed')

    async def test_consistent_multiple_pages_establish_negative_coverage(self):
        from baoxian_api.agent_runtime.upstream import ProductScope

        company = _aia_company(42)
        records = [
            {'id': product_id, 'name': name, 'salesStatus': 'off_sale'}
            for product_id, name in [(7, 'alpha'), (8, 'beta')]
        ]
        products = Mock(list=Mock(side_effect=lambda company_id, product_id=None: [
            item for item in records if product_id in (None, item['id'])
        ]))
        page = _catalog_page([{'productName': '官网独有'}], total=2)
        gateway = Mock(fetch_page=AsyncMock(return_value=page))

        def model(goal, system, config, task_id, tools):
            query = _tools(tools)['query_product_catalog']
            for status, keyword, index in [('停售', 'alpha', 1), ('停售', 'alpha', 0), ('停售', 'beta', 1),
                                            ('在售', 'alpha', 0), ('在售', 'alpha', 1)]:
                query({'sales_status': status, 'keyword': keyword, 'page_index': index})
            return {'status': 'completed'}

        result = await self._product_turn(ProductScope(company, (7, 8)), products, gateway, Mock(), model)
        self.assertEqual(result['delivery']['catalogGaps'], [
            {'productId': 7, 'status': 'not_found'}, {'productId': 8, 'status': 'partial'},
        ])
        self.assertEqual(result['delivery']['catalogPaginationConflicts'], [])

    async def test_product_requires_trusted_official_site_and_disclosure_stays_aia_only(self):
        from baoxian_api.agent_runtime.upstream import DisclosureScope, ProductScope, ProductServices, run_upstream

        other = {'id': 42, 'name': '其他保险公司', 'officialSiteUrl': 'https://other.example.test'}
        services = ProductServices(Mock(), Mock(), Mock(), Mock(), Mock())
        cases = [
            (ProductScope(other, (7,)), [_aia_company(132)], 'verified_official_company_required',
             {'product_services': services}),
            (ProductScope(other, (7,)), [{**other, 'officialSiteUrl': None}], 'verified_official_company_required',
             {'product_services': services}),
            (DisclosureScope(42, ('2026-Q3',)), [other], 'verified_aia_company_required',
             {'disclosure_gateway': Mock()}),
            (DisclosureScope(42, ('2026-Q3',)), [{**_aia_company(42), 'officialSiteUrl': 'https://aia.com.cn.example.test'}],
             'verified_aia_company_required', {'disclosure_gateway': Mock()}),
        ]
        with tempfile.TemporaryDirectory() as directory, patch(
            'baoxian_api.agent_runtime.upstream.run_hermes', return_value={'status': 'completed'},
        ) as host:
            for scope, records, reason, resources in cases:
                with self.subTest(scope=scope, records=records), self.assertRaisesRegex(ValueError, reason):
                    await run_upstream('获取官网资料', scope=scope, task_id='foreign-company',
                                       provider_config={}, output_dir=Path(directory) / type(scope).__name__,
                                       company_service=Mock(list=Mock(return_value=records)), **resources)
            host.assert_not_called()

    async def test_product_index_is_scoped_and_delivery_is_readable(self):
        from baoxian_api.agent_runtime.upstream import ProductScope, ProductServices, run_upstream

        products = Mock()
        products.get.return_value = {'id': 7, 'companyId': 3, 'name': '测试产品', 'salesStatus': 'on_sale'}
        scope = ProductScope(company=_aia_company(3), product_ids=(7,))

        def model(task_message, system_message, config, task_id, tools):
            functions = {tool['schema']['name']: tool['handler'] for tool in tools}
            self.assertEqual(set(functions), {
                'lookup_product_index', 'read_association_index', 'query_product_catalog',
                'acquire_product_document', 'prepare_numeric_handoff',
            })
            receipt = functions['lookup_product_index']({})
            self.assertEqual(receipt['products'], [products.get.return_value])
            return {'status': 'completed', 'turn': {'final_response': '索引已核对'}, 'tool_calls': []}

        with tempfile.TemporaryDirectory() as directory, patch(
            'baoxian_api.agent_runtime.upstream.run_hermes', side_effect=model,
        ):
            output = Path(directory) / 'task'
            result = await run_upstream(
                '核对产品资料', scope=scope, task_id='test-index', provider_config={}, output_dir=output,
                company_service=Mock(list=Mock(return_value=[scope.company])),
                product_services=ProductServices(products, Mock(), Mock(), Mock(), Mock()),
            )
            self.assertEqual(json.loads((output / result['manifestPath']).read_text(encoding='utf-8')), result)

        self.assertEqual(result['hermes']['status'], 'completed')
        self.assertEqual(result['delivery']['catalogGaps'], [{'productId': 7, 'status': 'unsearched'}])
        products.get.assert_called_once_with(7)

    async def test_registered_adapter_resolves_each_same_type_attachment_reference(self):
        from baoxian_api.agent_runtime.upstream import ProductScope, ProductServices, run_upstream
        from baoxian_api.company_registry import CatalogRegistration, CompanyRegistry
        from baoxian_api.official_catalog import Attachment, CatalogEntry, CatalogPage, CatalogRow, CatalogSource, RowRef

        company = {'id': 42, 'name': '测试保险股份有限公司', 'officialSiteUrl': 'https://third.example.test'}
        source = CatalogSource(company['officialSiteUrl'] + '/catalog')
        entry = CatalogEntry('product', '产品', source.url, first_cursor='start', sequential_pages=False)
        parts = tuple(Attachment('rates', key, 'rate_table', 'available', key, source.url + f'/{key}.pdf')
                      for key in ('a', 'b'))
        row = CatalogRow(RowRef(entry.key, '44', 'current'), '测试产品', source, parts, 'current')

        class ThirdAdapter:
            def __init__(self, gateway):
                pass

            def list_catalogs(self):
                return (entry,)

            async def read_page(self, query):
                return CatalogPage(source, (row,), next_cursor='done') if query.cursor == 'start' else CatalogPage(source)

        registry = CompanyRegistry(Mock(), (CatalogRegistration(company['name'], ('third.example.test',), ThirdAdapter),))
        products = Mock(list_catalog_products=Mock(return_value=[{'id': 7, 'name': row.name}]))
        processor = Mock(acquire_candidate=AsyncMock(return_value={
            'status': 'stored', 'attributionStatus': 'linked', 'linkedProductIds': [7],
        }), record_catalog_outcomes=AsyncMock())

        def model(goal, system, config, task_id, tools):
            handlers = _tools(tools)
            root = handlers['query_product_catalog']({'sales_status': '产品'})
            self.assertEqual(root['nextPageIndex'], 1, root)
            for item in root['candidates']:
                acquired = handlers['acquire_product_document']({'candidate_id': item['candidateId']})
                self.assertEqual(acquired['candidate']['matchStatus'], 'matched', acquired)
                self.assertEqual(acquired['candidate']['attachmentRef'], item['attachmentRef'])
            next_page = handlers['query_product_catalog']({'sales_status': '产品', 'page_index': 1})
            self.assertIsNone(next_page['nextPageIndex'], next_page)
            return {'status': 'completed'}

        with tempfile.TemporaryDirectory() as directory, patch(
            'baoxian_api.agent_runtime.upstream.run_hermes', side_effect=model,
        ):
            receipt = await run_upstream(
                '核对产品费率', scope=ProductScope(company, (7,)), task_id='third-adapter',
                provider_config={}, output_dir=Path(directory) / 'task',
                company_service=Mock(list=Mock(return_value=[company])),
                product_services=ProductServices(products, Mock(), registry, processor, Mock()),
            )
        self.assertEqual([item['candidate']['downloadUrl'] for item in receipt['delivery']['acquisitions']],
                         [part.url for part in parts])

    async def test_catalog_uses_confirmed_name_and_sales_status_like_worker(self):
        from baoxian_api.agent_runtime.upstream import ProductScope, ProductServices, run_upstream

        products = Mock()
        products.list.return_value = [{
            'id': 7, 'companyId': 3, 'name': '来源原名', 'salesStatus': 'off_sale',
            'confirmedName': '核准名称', 'confirmedSalesStatus': 'on_sale',
        }]
        products.list_catalog_products.return_value = products.list.return_value
        from baoxian_api.aia_adapter import AiaAdapter

        gateway = Mock(fetch_page=AsyncMock(return_value=_catalog_page([
            {'productName': '核准名称', 'productItem': '/terms.pdf'},
        ])))
        catalog = AiaAdapter(gateway)
        company = _aia_company(3)

        def model(task_message, system_message, config, task_id, tools):
            functions = {tool['schema']['name']: tool['handler'] for tool in tools}
            receipt = functions['query_product_catalog']({'sales_status': '在售', 'keyword': '核准'})
            self.assertEqual(receipt['matchedProductIds'], [7], receipt)
            self.assertEqual(receipt['candidates'][0]['productIds'], [7])
            return {'status': 'completed', 'tool_calls': []}

        with tempfile.TemporaryDirectory() as directory, patch(
            'baoxian_api.agent_runtime.upstream.run_hermes', side_effect=model,
        ):
            result = await run_upstream(
                '核对更正后的产品', scope=ProductScope(company, (7,)), task_id='corrected',
                provider_config={}, output_dir=Path(directory) / 'task',
                company_service=Mock(list=Mock(return_value=[company])),
                product_services=ProductServices(products, Mock(), catalog, Mock(), Mock()),
            )

        gateway.fetch_page.assert_awaited_once()
        self.assertEqual(json.loads(gateway.fetch_page.await_args.args[1]['body'])['like'], '核准')
        self.assertEqual(result['delivery']['catalogGaps'], [])

    async def test_interrupted_disclosure_delivers_explicit_unsearched_scope(self):
        from baoxian_api.agent_runtime.upstream import DisclosureScope, run_upstream

        with tempfile.TemporaryDirectory() as directory, patch(
            'baoxian_api.agent_runtime.upstream.run_hermes',
            return_value={'status': 'interrupted', 'tool_calls': []},
        ):
            result = await run_upstream(
                '取得概况和两期偿付能力报告', scope=DisclosureScope(132, ('2026-Q2', '2026-Q3')),
                task_id='interrupted', provider_config={}, output_dir=Path(directory) / 'task',
                company_service=Mock(list=Mock(return_value=[_aia_company(132)])),
                disclosure_gateway=Mock(),
            )
        self.assertEqual(result['hermes']['status'], 'interrupted')
        self.assertEqual(result['delivery']['coverage'], [
            {'kind': 'profile', 'status': 'unsearched'},
            {'kind': 'solvency', 'period': '2026-Q2', 'status': 'unsearched'},
            {'kind': 'solvency', 'period': '2026-Q3', 'status': 'unsearched'},
        ])

    async def test_disclosure_retry_keeps_success_and_both_readable_attempts(self):
        from baoxian_api.agent_runtime.upstream import DisclosureScope, run_upstream

        candidate = {'candidateId': 'report', 'reportPeriod': '2026-Q3', 'kind': 'solvency'}
        query = {'status': 'searched', 'kind': 'solvency', 'periods': ['2026-Q3'],
                 'candidates': [candidate], 'resultPath': 'query.json'}
        report = b'controlled disclosure original'
        attempts = [
            {'status': 'acquired', 'candidate': candidate, 'issues': [], 'resultPath': 'acquired.json',
             'original': {'path': 'original.pdf', 'sha256': hashlib.sha256(report).hexdigest()}},
            {'status': 'acquisition_failed', 'candidate': candidate, 'original': None,
             'issues': [{'reason': 'http_error'}], 'resultPath': 'failed.json'},
        ]

        def model(goal, system, config, task_id, tools):
            handlers = _tools(tools)
            discovered = handlers['query_company_disclosures']({'kind': 'solvency'})
            for status in ('acquired', 'acquisition_failed'):
                acquired = handlers['acquire_company_disclosure']({'candidate_id': discovered['candidates'][0]['candidateId']})
                self.assertEqual(acquired['status'], status)
            return {'status': 'completed'}

        with tempfile.TemporaryDirectory() as directory, patch(
            'baoxian_api.agent_runtime.upstream.run_hermes', side_effect=model,
        ), patch('baoxian_api.agent_runtime.upstream.AiaCompanyDisclosures') as disclosures:
            output = Path(directory) / 'task'
            deliveries = output / 'd'
            pending_attempts = iter(attempts)

            async def acquire(candidate_id):
                self.assertEqual(candidate_id, 'report')
                receipt = next(pending_attempts)
                deliveries.mkdir(exist_ok=True)
                (deliveries / receipt['resultPath']).write_text(json.dumps(receipt), encoding='utf-8')
                if receipt['original']:
                    (deliveries / 'original.pdf').write_bytes(report)
                return receipt

            disclosures.return_value.discover = AsyncMock(return_value=query)
            disclosures.return_value.acquire = AsyncMock(side_effect=acquire)
            result = await run_upstream(
                '收集友邦偿付能力报告', scope=DisclosureScope(132, ('2026-Q3',)),
                task_id='retry', provider_config={}, output_dir=output, disclosure_gateway=Mock(),
                company_service=Mock(list=Mock(return_value=[_aia_company(132)])),
            )
            delivery = json.loads((output / result['manifestPath']).read_bytes())['delivery']
            acquired, = delivery['acquisitions']
            self.assertEqual(acquired['status'], 'acquired')
            self.assertEqual(delivery['coverage'][-1], {'kind': 'solvency', 'period': '2026-Q3', 'status': 'acquired'})
            self.assertEqual((deliveries / acquired['original']['path']).read_bytes(), report)
            self.assertEqual([json.loads((output / receipt['taskResultPath']).read_bytes())
                              for receipt in delivery['acquisitionAttempts']], attempts)


def _call(call_id, name, **arguments):
    return {'id': call_id, 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(arguments)}}


@contextmanager
def _controlled_provider(step):
    requests, errors = [], []

    class Model(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            receipts = {message['tool_call_id']: json.loads(message['content']) for message in body['messages']
                        if message['role'] == 'tool'}
            requests.append(body)
            try:
                action = step(len(requests) - 1, receipts)
            except Exception as error:
                errors.append(error)
                self.send_error(400, 'Unexpected tool receipt')
                return
            message = {'role': 'assistant', 'content': action if isinstance(action, str) else None}
            finish = 'stop'
            if isinstance(action, list):
                message['tool_calls'] = action
                finish = 'tool_calls'
            header = {'id': f'controlled-{len(requests)}', 'created': 1, 'model': 'upstream-loopback'}
            if body.get('stream'):
                if finish == 'tool_calls':
                    message['tool_calls'] = [dict(call, index=index) for index, call in enumerate(action)]
                chunks = [
                    {'choices': [{'index': 0, 'delta': message, 'finish_reason': None}]},
                    {'choices': [{'index': 0, 'delta': {}, 'finish_reason': finish}]},
                ]
                raw = ''.join(f'data: {json.dumps({**header, "object": "chat.completion.chunk", **chunk})}\n\n'
                              for chunk in chunks) + 'data: [DONE]\n\n'
                content_type = 'text/event-stream'
            else:
                raw = json.dumps({**header, 'object': 'chat.completion',
                                  'choices': [{'index': 0, 'message': message, 'finish_reason': finish}]})
                content_type = 'application/json'
            payload = raw.encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    with ThreadingHTTPServer(('127.0.0.1', 0), Model) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield {
                'provider': 'custom', 'api_mode': 'chat_completions',
                'base_url': f'http://127.0.0.1:{server.server_port}/v1', 'model': 'upstream-loopback',
                'api_key': 'loopback-fake-key', 'enabled_toolsets': [], 'max_iterations': 12,
                'run_budget_seconds': 90, 'skip_memory': True, 'skip_context_files': True,
            }, requests
        finally:
            server.shutdown()
            thread.join()
        if errors:
            raise errors[0]


class RealUpstreamRuntimeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = os.getenv('BAOXIAN_UPSTREAM_TMP')
        if os.getenv('BAOXIAN_UPSTREAM_KEEP_EVIDENCE') == '1':
            self.output = Path(tempfile.mkdtemp(prefix='u-', dir=root)) / 't'
        else:
            directory = tempfile.TemporaryDirectory(prefix='u-', dir=root)
            self.addCleanup(directory.cleanup)
            self.output = Path(directory.name) / 't'

    def assert_delivery(self, result, requests, names):
        self.assertEqual(result['hermes']['status'], 'completed', result['hermes'])
        self.assertEqual(result['hermes']['cleanup'], {'agent_closed': True, 'tools_released': True, 'errors': []})
        self.assertEqual(set(result['tools']), names)
        for request in requests:
            self.assertEqual({tool['function']['name'] for tool in request['tools']}, names)
        manifest = self.output / result['manifestPath']
        self.assertEqual(json.loads(manifest.read_bytes()), result)
        if os.getenv('BAOXIAN_UPSTREAM_KEEP_EVIDENCE') == '1':
            print(f'Upstream evidence {manifest}')

    def _products(self):
        from baoxian_api.companies import MySQLCompanyService
        from test_company_api import test_database_url
        from test_product_api import test_crawl_url

        product_url, crawl_url = test_database_url(), test_crawl_url()
        product_db = MySQLCompanyService(product_url)._connect()
        self.addCleanup(product_db.close)
        crawl_db = MySQLCompanyService(crawl_url)._connect()
        self.addCleanup(crawl_db.close)
        pc, cc = product_db.cursor(), crawl_db.cursor()
        name = 'upstream-' + uuid4().hex
        legal_name = _aia_company(0)['name']
        pc.execute('SELECT id FROM company WHERE name=%s', (legal_name,))
        existing = pc.fetchone()
        if existing is None:
            pc.execute('INSERT INTO company (name,official_site_url) VALUES (%s,%s)',
                       (legal_name, _aia_company(0)['officialSiteUrl']))
        company = _aia_company(existing['id'] if existing else pc.lastrowid)
        product_ids = []
        for suffix, status in [('同名', 'on_sale'), ('同名', 'off_sale'), ('同名', 'disabled'),
                               ('搜完无匹配', 'off_sale'), ('独立产品', 'off_sale')]:
            product = name + suffix
            pc.execute('INSERT INTO product (company_id,name,normalized_name,sales_status,status_fetched_at,'
                       'source_url,category_code,category_name) VALUES (%s,%s,%s,%s,UTC_TIMESTAMP(),%s,%s,%s)',
                       (company['id'], product, product, status, 'https://tiaokuan.iachina.cn/#/index', 'life', '人寿'))
            product_ids.append(pc.lastrowid)
        selected_ids = product_ids[:2] + product_ids[3:]
        scope = {'company': company, 'products': [{'id': product_id} for product_id in selected_ids]}
        cc.execute("INSERT INTO crawl_task (type,status,scope,config) VALUES ('company_documents','queued',%s,%s)",
                   (json.dumps(scope), json.dumps({'retryAttempts': 1, 'requestTimeoutMs': 1000})))
        task_id = cc.lastrowid

        def cleanup():
            for table in ('review_item', 'document_failure', 'document_snapshot', 'product_document_status'):
                cc.execute(f'DELETE FROM {table} WHERE task_id=%s', (task_id,))
            cc.execute('DELETE FROM crawl_task WHERE id=%s', (task_id,))
            pc.execute('DELETE FROM document WHERE product_id IN %s OR (product_id IS NULL AND download_url LIKE %s)',
                       (tuple(product_ids), f'%/{name}/%'))
            pc.execute('DELETE FROM product WHERE id IN %s', (tuple(product_ids),))
            if existing is None:
                pc.execute('DELETE FROM company WHERE id=%s', (company['id'],))

        self.addCleanup(cleanup)
        return product_url, crawl_url, name, company, tuple(product_ids), task_id

    async def test_hermes_tools_write_and_read_latest_official_result_with_current_source(self):
        from baoxian_api.agent_runtime.upstream import ProductScope, ProductServices, run_upstream
        from baoxian_api.aia_adapter import AiaAdapter
        from baoxian_api.company_worker import CompanyDocumentProcessor
        from baoxian_api.document_ingestion import DocumentIngestionService
        from baoxian_api.products import MySQLProductService
        from baoxian_api.review_reporter import MySQLReviewReporter
        from test_document_ingestion import MemoryStorage

        product_url, crawl_url, name, company, ids, task_id = self._products()
        product_id = ids[-1]
        products = MySQLProductService(product_url, crawl_url)
        product = products.get(product_id)
        path = f'/{name}/terms.pdf'
        candidate = {
            'productIds': [product_id], 'type': 'clause', 'title': '条款',
            'downloadUrl': company['officialSiteUrl'] + path,
            'sourcePageUrl': company['officialSiteUrl'], 'snapshotHtml': '<html>官网原件</html>',
        }
        pdf = {'ok': True, 'body': b'%PDF-terms', 'contentType': 'application/pdf'}
        download = AsyncMock(return_value=pdf)
        ingestion = DocumentIngestionService(product_url, crawl_url, MemoryStorage(), download)
        await ingestion.ingest_candidate(company['id'], candidate, product_id=product_id, task_id=task_id)
        previous = products.get(product_id)['sources']
        gateway = Mock(fetch_page=AsyncMock(side_effect=[
            {'html': '<html>目录暂不可读</html>'},
            _catalog_page([{'productName': product['name'], 'productItem': path}]),
            _catalog_page([]),
            _catalog_page([]),
        ]))
        review = MySQLReviewReporter(crawl_url)
        processor = CompanyDocumentProcessor(crawl_url, None, ingestion, review)

        def model(goal, system, config, runtime_task_id, tools):
            handlers = _tools(tools)

            def check(status, reason=None, sources=None):
                row, = handlers['lookup_product_index']({})['products']
                clause = next(material for material in row['materials'] if material['type'] == 'clause')
                self.assertEqual(clause['status'], 'downloaded')
                self.assertEqual(clause['officialResult']['status'], status)
                self.assertEqual(clause['officialResult']['taskId'], task_id)
                if reason:
                    self.assertIn(reason, clause['officialResult']['reason'])
                if sources is not None:
                    self.assertEqual(row['sources'], sources)
                return row['sources']

            check('downloaded', sources=previous)
            failed = handlers['query_product_catalog']({'sales_status': '停售'})
            self.assertTrue(failed['failure'])
            check('search_failed', failed['failure']['message'], previous)
            query = handlers['query_product_catalog']({'sales_status': '停售'})
            reference, = query['candidates']
            download.return_value = {'ok': False, 'reason': 'network', 'message': '下载超时'}
            acquisition = handlers['acquire_product_document']({'candidate_id': reference['candidateId']})
            self.assertEqual(acquisition['status'], 'failed')
            check('download_failed', '下载超时', previous)
            download.return_value = pdf
            acquisition = handlers['acquire_product_document']({'candidate_id': reference['candidateId']})
            self.assertEqual(acquisition['attributionStatus'], 'linked')
            self.assertEqual(check('downloaded')[0]['documentId'], previous[0]['documentId'])
            handlers['query_product_catalog']({'sales_status': '在售'})
            row, = handlers['lookup_product_index']({})['products']
            rates = next(material for material in row['materials'] if material['type'] == 'rate_table')
            self.assertEqual(rates['officialResult'], {
                'status': 'not_found', 'reason': '官网查全未见，协会披露情况未知', 'taskId': task_id,
            })
            return {'status': 'completed'}

        with patch('baoxian_api.agent_runtime.upstream.run_hermes', side_effect=model):
            await run_upstream(
                '获取友邦产品资料', scope=ProductScope(company, (product_id,), crawl_task_id=task_id),
                task_id='official-result', provider_config={}, output_dir=self.output,
                company_service=Mock(list=Mock(return_value=[company])),
                product_services=ProductServices(products, Mock(), AiaAdapter(gateway), processor, Mock()),
            )

    @unittest.skipUnless(os.getenv('BAOXIAN_UPSTREAM_SMOKE') == '1', 'requires the isolated pinned Hermes and test databases')
    async def test_product_loop_follows_catalog_receipts_and_reads_back_partial_delivery(self):
        import httpx
        from fastapi.testclient import TestClient

        from baoxian_api.agent_runtime.artifacts import TaskArtifacts
        from baoxian_api.agent_runtime.upstream import ProductScope, ProductServices, run_upstream
        from baoxian_api.aia_adapter import ENDPOINT, AiaAdapter
        from baoxian_api.app import create_app
        from baoxian_api.association import AssociationAdapter
        from baoxian_api.companies import MySQLCompanyService
        from baoxian_api.company_gateway import CompanyHttpGateway
        from baoxian_api.company_worker import CompanyDocumentProcessor
        from baoxian_api.document_ingestion import DocumentIngestionService
        from baoxian_api.documents import DocumentService
        from baoxian_api.downloader import download_pdf
        from baoxian_api.products import MySQLProductService
        from baoxian_api.review_reporter import MySQLReviewReporter
        from baoxian_api.tasks import MySQLTaskService
        from test_document_ingestion import MemoryStorage

        product_url, crawl_url, name, company, ids, crawl_task_id = self._products()
        selected_ids = ids[:2] + ids[3:]
        pdf = (Path(__file__).parent / 'fixtures/numeric_agent_eval/continuation.pdf').read_bytes()
        digest = '991f99ddc86c0dd5e31eee173f680420b55267953d2bd22b4566716417e8e3ab'
        origin = f'https://www.aia.com.cn/{name}/'

        class Association:
            site_url = 'https://tiaokuan.iachina.cn/#/index'

            async def list_product_page(self, category, page, page_size):
                return {'records': [{'companyName': company['name'], 'productName': name + '同名', 'salesStatusRaw': '在售',
                                     'recordId': 'record-1'}], 'sourceUrl': self.site_url, 'total': 2}

        def respond(request):
            if str(request.url) == ENDPOINT:
                args = json.loads(request.content)
                index, size = (args['page'][key] for key in ('index', 'pageSize'))
                count = 2
                if args['status'] == '在售':
                    rows = [{'productName': name + '同名', 'productStatus': '在售', 'productItem': origin + 'terms.pdf',
                             'ratesTable': origin + 'rate.pdf', 'productInstruction': origin + 'prospectus.pdf',
                             'cashValueTable': origin + 'pending-cash.pdf'}] if index == 0 else [
                        {'productName': name + '独立产品', 'cashValueTable': origin + 'cash.pdf'}]
                elif args['like'] == '搜完无匹配':
                    count, rows = 0, []
                elif args['like'] == '故障样例':
                    return httpx.Response(503)
                elif index == 1:
                    rows = [{'productName': '官网独有'}]
                else:
                    rows = [{'productName': name + '同名', 'productStatus': '停售', 'productItem': origin + 'old.pdf',
                             'cashValueTable': origin + 'too-big.pdf'}]
                return httpx.Response(200, json={'success': True, 'product_publish': {
                    'records': rows, 'index': index, 'pageSize': size, 'totalPage': count,
                }})
            self.assertTrue(str(request.url).startswith(origin), str(request.url))
            if request.url.path.endswith('too-big.pdf'):
                return httpx.Response(200, headers={'content-length': '104857601', 'content-type': 'application/pdf'})
            return httpx.Response(200, content=pdf, headers={'content-type': 'application/pdf'})

        def step(index, receipts):
            if index == 0:
                return [_call('index', 'read_association_index', category='life'),
                        _call('local', 'lookup_product_index'),
                        _call('on', 'query_product_catalog', sales_status='在售', page_size=1),
                        _call('off', 'query_product_catalog', sales_status='停售', page_size=1)]
            if index == 1:
                self.assertEqual(receipts['index']['products'][0]['sourceRecordId'], 'record-1')
                self.assertEqual({p['id'] for p in receipts['local']['products']}, set(selected_ids))
                return [_call('index-next', 'read_association_index', category='life', cursor=receipts['index']['nextCursor']),
                        *[_call(f'{key}-next', 'query_product_catalog', sales_status=status, page_size=1,
                                page_index=receipts[key]['nextPageIndex']) for key, status in [('on', '在售'), ('off', '停售')]],
                        *[_call(f'{key}-{item["type"]}', 'acquire_product_document', candidate_id=item['candidateId'])
                          for key in ('on', 'off') for item in receipts[key]['candidates']]]
            if index == 2:
                self.assertEqual(receipts['off-next']['unmatchedRows'], [{'productName': '官网独有'}])
                cash = receipts['on-next']['candidates'][0]['candidateId']
                return [_call('off-narrow', 'query_product_catalog', sales_status='停售', keyword='搜完无匹配'),
                        _call('off-error', 'query_product_catalog', sales_status='停售', keyword='故障样例'),
                        _call('cash', 'acquire_product_document', candidate_id=cash)]
            if index == 3:
                self.assertEqual(receipts['off-error']['failure']['httpStatus'], 503)
                cash = receipts['cash']['candidate']['candidateId']
                return [_call('handoff', 'prepare_numeric_handoff', candidate_id=cash),
                        _call('repeat', 'acquire_product_document', candidate_id=cash)]
            self.assertEqual(receipts['handoff']['status'], 'ready')
            self.assertEqual(receipts['repeat']['documentId'], receipts['handoff']['documentId'])
            return '交付独立产品现金价值表。同名资料保留归属待确认及下载超限证据。'

        async def wait(host, interval):
            pass

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            async def download(url, **config):
                return await download_pdf(url, client=client, **config)

            storage = MemoryStorage()
            gateway = CompanyHttpGateway(client, lambda: {'retryAttempts': 1, 'domainIntervalMs': 0,
                                                           'requestTimeoutMs': 1000}, wait)
            documents = DocumentService(product_url, crawl_url, storage)
            reporter = MySQLReviewReporter(crawl_url, product_url)
            processor = CompanyDocumentProcessor(crawl_url, None, DocumentIngestionService(
                product_url, crawl_url, storage, download,
            ), reporter)
            services = ProductServices(MySQLProductService(product_url, crawl_url), AssociationAdapter(Association(), 1),
                                       AiaAdapter(gateway), processor, documents)
            with _controlled_provider(step) as (config, requests):
                result = await run_upstream('获取已选产品的资料',
                                            scope=ProductScope(company, selected_ids, ('life',), crawl_task_id),
                                            task_id='upstream-product', provider_config=config, output_dir=self.output,
                                            company_service=MySQLCompanyService(product_url),
                                            product_services=services)

        self.assert_delivery(result, requests, {
            'lookup_product_index', 'read_association_index', 'query_product_catalog', 'acquire_product_document',
            'prepare_numeric_handoff',
        })
        delivery = result['delivery']
        self.assertEqual(delivery['catalogGaps'], [{'productId': ids[3], 'status': 'not_found'}])
        self.assertEqual(len(delivery['pendingAttribution']), 6)
        pending = next(item for item in delivery['pendingAttribution']
                       if item['candidate']['downloadUrl'] == origin + 'old.pdf')
        self.assertEqual(pending['candidate']['productIds'], list(ids[:2]))
        self.assertEqual(pending['candidate']['identityCandidateProductIds'], list(ids[:3]))
        self.assertEqual(pending['candidate']['sourceRef']['pageIndex'], 0)
        self.assertIsInstance(pending['reviewItemId'], int)
        review = next(item for item in reporter.list(status='pending', item_type='document_attribution')
                      if item['id'] == pending['reviewItemId'])['payload']
        self.assertEqual(review['candidate']['identityCandidateProductIds'], list(ids[:3]))
        self.assertEqual((review['documentId'], review['sourceId']), (pending['documentId'], pending['reviewSourceId']))
        self.assertEqual({item['status'] for item in services.products.get(ids[2])['materials']}, {'not_run'})
        failure, = delivery['downloadFailures']
        self.assertEqual(failure['reason'], 'too_large')
        self.assertIn('104857601', failure['message'])
        self.assertEqual(MySQLTaskService(crawl_url).get(crawl_task_id)['status'], 'queued')
        self.assertEqual({a['candidate']['type'] for a in delivery['acquisitions']
                          if a.get('linkedProductIds')}, {'cash_value_table'})
        self.assertEqual([a['linkedProductIds'] for a in delivery['acquisitions'] if a.get('linkedProductIds')], [[ids[4]]])
        handoff, = delivery['numericHandoffs']
        self.assertEqual(handoff['sha256'], digest)
        self.assertEqual(handoff['versionStatus'], 'current')
        self.assertIn('versionEvidence', handoff['candidate'])
        layout_bytes = (self.output / handoff['layoutPath']).read_bytes()
        self.assertEqual(hashlib.sha256(layout_bytes).hexdigest(), handoff['layoutSha256'])
        with TestClient(create_app(internal_api_token='token', document_service=documents)) as api:
            headers = {'Authorization': 'Bearer token'}
            url = f'/api/documents/{handoff["documentId"]}'
            self.assertEqual(api.get(f'{url}/file', headers=headers).content, pdf)
            self.assertEqual(api.get(f'{url}/layout', headers=headers).json(), json.loads(layout_bytes))
            source = api.get(f'/api/document-sources/{handoff["sourceId"]}/snapshot', headers=headers)
            self.assertEqual(source.status_code, 200)
            self.assertIn('cash.pdf', source.text)
        bound = TaskArtifacts(self.output / handoff['pdfPath'], self.output / handoff['layoutPath'], self.output / 'bind')
        self.assertEqual(bound.source_sha256, digest)
        self.assertEqual(bound.read_layout()['document_version_id'], handoff['documentVersionId'])
        print(f'Product Hermes requests={len(requests)} PDF={digest} layout={handoff["layoutSha256"]} '
              f'documentVersionId={handoff["documentVersionId"]}')

    @unittest.skipUnless(os.getenv('BAOXIAN_UPSTREAM_SMOKE') == '1', 'requires the isolated pinned Hermes and test databases')
    @unittest.skipUnless(os.getenv('BAOXIAN_AIA_DISCLOSURE_FIXTURES'), 'requires the bounded T03 official captures')
    async def test_disclosure_loop_reads_official_profile_and_report_versions(self):
        import httpx

        from baoxian_api.agent_runtime.upstream import DisclosureScope, run_upstream
        from baoxian_api.company_disclosures import PROFILE_URL, SOLVENCY_URL
        from baoxian_api.company_gateway import CompanyHttpGateway

        fixtures = Path(os.environ['BAOXIAN_AIA_DISCLOSURE_FIXTURES'])
        report_routes = {
            '2026年2季度偿付能力报告摘要.pdf': ('q2.pdf', '8b32aa9acf6fd14c70ffa0305affb0f1e70eec8cd4b078306130d277cebdfae8'),
            '2026年3季度偿付能力报告摘要.pdf': ('q3.pdf', 'a33edce6c9f5ab0e801d1a7b29de9a3d9087c33c64d0189af5e30328cbf30aaa'),
            '2026年3季度偿付能力报告摘要（更正）.pdf': ('q3-corrected.pdf', 'd344c1bac2099560a0e1ff73473e03f684198c98194a881a4b5982b3082712f9'),
        }
        pages = {PROFILE_URL: 'profile.html', SOLVENCY_URL: 'directory.html'}
        downloaded = set()

        def respond(request):
            if str(request.url) in pages:
                return httpx.Response(200, content=(fixtures / pages[str(request.url)]).read_bytes(),
                                      headers={'content-type': 'text/html; charset=utf-8'})
            filename, _ = report_routes[unquote(request.url.path.rsplit('/', 1)[-1])]
            if filename == 'q2.pdf' and filename in downloaded:
                return httpx.Response(503)
            downloaded.add(filename)
            return httpx.Response(200, content=(fixtures / filename).read_bytes(), headers={'content-type': 'application/pdf'})

        def step(index, receipts):
            if index == 0:
                return [_call('profile', 'query_company_disclosures', kind='profile'),
                        _call('solvency', 'query_company_disclosures', kind='solvency')]
            if index == 1:
                self.assertEqual(len(receipts['solvency']['candidates']), 3)
                return [_call(f'acquire-{source}-{i}', 'acquire_company_disclosure', candidate_id=item['candidateId'])
                        for source in ('profile', 'solvency') for i, item in enumerate(receipts[source]['candidates'])]
            self.assertEqual(receipts['acquire-profile-0']['facts']['establishedOn']['value'], '2020-07-09')
            if index == 2:
                q2 = next(item for item in receipts['solvency']['candidates'] if item['reportPeriod'] == '2026-Q2')
                return [_call('retry-q2', 'acquire_company_disclosure', candidate_id=q2['candidateId'])]
            self.assertEqual(receipts['retry-q2']['status'], 'acquisition_failed')
            return '公司概况及两期偿付能力资料已取得，保留第三季度原版与更正版。'

        async def wait(host, interval):
            pass

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            gateway = CompanyHttpGateway(client, lambda: {'retryAttempts': 1, 'domainIntervalMs': 0,
                                                           'requestTimeoutMs': 1000}, wait)
            with _controlled_provider(step) as (config, requests):
                result = await run_upstream('获取友邦概况和偿付能力报告', scope=DisclosureScope(132, ('2026-Q2', '2026-Q3')),
                                            task_id='upstream-disclosure', provider_config=config, output_dir=self.output,
                                            company_service=Mock(list=Mock(return_value=[_aia_company(132)])),
                                            disclosure_gateway=gateway)

        self.assert_delivery(result, requests, {'query_company_disclosures', 'acquire_company_disclosure'})
        self.assertEqual([scope['status'] for scope in result['delivery']['coverage']], ['acquired'] * 3)
        failed, = [item for item in result['delivery']['acquisitionAttempts'] if item['status'] == 'acquisition_failed']
        self.assertEqual(failed['candidate']['reportPeriod'], '2026-Q2')
        self.assertEqual(json.loads((self.output / failed['taskResultPath']).read_bytes())['status'], 'acquisition_failed')
        for receipt in result['delivery']['acquisitions']:
            saved = json.loads((self.output / receipt['taskResultPath']).read_bytes())
            self.assertEqual(saved, {key: value for key, value in receipt.items() if key != 'taskResultPath'})
            original = saved['original']
            self.assertEqual(hashlib.sha256((self.output / 'd' / original['path']).read_bytes()).hexdigest(), original['sha256'])
            facts = saved['facts']
            if saved['candidate']['kind'] == 'profile':
                self.assertEqual(original['sha256'], 'fed1e0f5a275730a7d9549591e32175fd44d6dbc7d220733a5922194c40aa989')
                self.assertEqual((facts['establishedOn']['value'], facts['predecessorEstablishedOn']['value']),
                                 ('2020-07-09', '1992-09-29'))
                continue
            _, expected_hash = report_routes[unquote(original['url'].rsplit('/', 1)[-1])]
            self.assertEqual(original['sha256'], expected_hash)
            quarter = saved['candidate']['reportPeriod']
            ratios, periods = (('245.19', '347.60'), ['2025-Q4', '2026-Q1']) if quarter == '2026-Q2' else (
                ('225.02', '317.40'), ['2026-Q1', '2026-Q2'],
            )
            self.assertEqual(tuple(facts[key]['value'] for key in ('coreSolvencyRatio', 'comprehensiveSolvencyRatio')), ratios)
            self.assertEqual([rating['period'] for rating in facts['riskRatings']], periods)
        print(f'Disclosure Hermes requests={len(requests)} acquired=4, hashes verified')
