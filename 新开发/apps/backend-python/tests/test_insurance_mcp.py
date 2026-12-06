"""Exercise the public stdio entry point against the real, isolated HTTP API."""

import asyncio
from contextlib import asynccontextmanager, closing
from copy import deepcopy
from datetime import timedelta
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
from threading import Barrier, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx
import uvicorn
from baoxian_api.app import create_app
from baoxian_api.client_credentials import ClientCredentials
from baoxian_api.company_materials import CompanyMaterials
from baoxian_api.company_profile import CompanyProfileUnavailable
from baoxian_api.illustration import read_external
from baoxian_api.insurance_conversation import ConversationService, ConversationTools
from baoxian_api.quote_cases import QuoteCases
from test_benefits import GROUP, setup as benefit_fixture
from test_conversation_materials import MaterialDocuments, MaterialProducts
from test_company_materials_query import PATH as MATERIALS_PATH, query_services
from test_company_profile_lookup import LOOKUP, fact_row, profile_fixture
from test_dividend_queries import (
    COMPANY_ID, PRODUCT_PATH, SERIES, SERIES_PATH, SUMMARY_PATH, DividendProducts, HistoryFixture, companies,
)
from test_cash_value_model import sample
from test_illustration import RULE
from test_insurance_conversation import ControlledRunner, RATE, lookup, read
from test_up14_identity_dividends import OFFICIAL_NAME, chinalife_snapshots

try:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
except ModuleNotFoundError as exc:
    if exc.name != 'mcp':
        raise
    ClientSession = None


@unittest.skipIf(ClientSession is None, 'install the optional mcp extra')
class InsuranceMcpTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.credentials = ClientCredentials(self.directory / 'clients.sqlite3')
        self.token = self.credentials.issue('A', 'person-a', 'workbuddy')
        self.products = MaterialProducts()
        self.documents = MaterialDocuments()
        self.runner = ControlledRunner()
        self.conversations = ConversationService(self.directory, self.runner, self.runner)
        self.url = self.start_http(self.conversations)

    @staticmethod
    def snapshot(product_id):
        formulas = asyncio.run(read(product_id))
        return dict(formulas=formulas, rates=[RATE], gaps=[])

    def start_http(self, conversations, *, tenant_conversations=None, crawl_access=None, illustration_lookup=lookup,
                   review_service=None, company_service=None, dividend_history=None, company_materials=None):
        async def reader(product_id):
            return await asyncio.to_thread(self.snapshot, product_id)

        app = create_app(internal_api_token='mcp-test-token', product_service=self.products,
                         document_service=self.documents, client_credentials=self.credentials,
                         illustration_reader=reader, illustration_lookup=illustration_lookup,
                         conversation_service=conversations, tenant_conversations=tenant_conversations,
                         quote_cases=QuoteCases(self.directory / 'quotes.sqlite3'), crawl_access=crawl_access,
                         review_service=review_service, company_service=company_service, dividend_history=dividend_history,
                         company_materials=company_materials)
        listener = self.enterContext(socket.socket())
        listener.bind(('127.0.0.1', 0))
        listener.listen()
        server = uvicorn.Server(uvicorn.Config(app, log_level='critical', lifespan='off'))
        thread = Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
        thread.start()
        self.http_server = server, thread
        self.addCleanup(self.stop_http, server, thread)
        return f'http://127.0.0.1:{listener.getsockname()[1]}'

    def stop_http(self, server, thread):
        server.should_exit = True
        thread.join(5)
        self.assertFalse(thread.is_alive())

    def http_client(self, token):
        return httpx.AsyncClient(base_url=self.url, headers={'Authorization': f'Bearer {token}'}, trust_env=False)

    @asynccontextmanager
    async def connect(self, token=None, *, assistant=True, tenant_assistant=False, crawl_enabled=False):
        args = ['-m', 'baoxian_api.insurance_mcp']
        environment = dict(os.environ, INSURANCE_MCP_BASE_URL=self.url,
                           INSURANCE_MCP_CLIENT_TOKEN=self.token if token is None else token,
                           INTERNAL_API_TOKEN='mcp-test-token')
        environment.pop('INSURANCE_ASSISTANT_MCP_CLIENT_TOKEN', None)
        environment['INSURANCE_CRAWL_ENABLED'] = '1' if crawl_enabled else '0'
        if assistant:
            args.append('--assistant')
            environment.update(INSURANCE_ASSISTANT_MCP_BASE_URL=self.url,
                               INTERNAL_API_TOKEN='mcp-test-token' if token is None else token)
            if tenant_assistant:
                environment.update(INSURANCE_ASSISTANT_MCP_CLIENT_TOKEN=token, INTERNAL_API_TOKEN='mcp-test-token')
        params = StdioServerParameters(
            command=sys.executable, args=args, env=environment,
        )
        with tempfile.TemporaryFile(mode='w+', encoding='utf-8', errors='replace') as errlog:
            try:
                async with stdio_client(params, errlog=errlog) as (reader, writer):
                    async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=10)) as client:
                        await client.initialize()
                        yield client
            except BaseException:
                errlog.seek(0)
                diagnostics = errlog.read().strip()
                if diagnostics:
                    print(diagnostics, file=sys.stderr)
                raise

    async def call(self, client, name, arguments, *, error=False):
        reply = await client.call_tool(name, arguments)
        self.assertEqual(reply.isError, error, reply.content)
        self.assertIsNotNone(reply.structuredContent, reply.content)
        return reply.structuredContent

    async def test_optional_crawl_tools_forward_trusted_credential_and_stable_request(self):
        from baoxian_api.conversation_crawl import CrawlError

        task = dict(task_id=56, status='queued', type='company_documents', company_id=7,
                    product_ids=[382], read_count=0, unit_counts={'pending': 1}, failed_units=[])

        class CrawlAccess:
            async def submit(inner, principal, product_ids, request_id):
                self.assertEqual((principal.tenant_id, principal.client_id), ('A', 'workbuddy'))
                self.assertEqual((product_ids, request_id), ([382], 'crawl-request'))
                return task

            def read(inner, principal, task_id):
                if principal.tenant_id != 'A' or task_id != 56:
                    raise CrawlError(404, 'task_not_found', '采集任务不存在')
                return task

        self.url = self.start_http(self.conversations, crawl_access=CrawlAccess())
        async with self.connect(assistant=False) as client:
            self.assertNotIn('submit_company_document_task', {tool.name for tool in (await client.list_tools()).tools})
        async with self.connect(assistant=False, crawl_enabled=True) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            self.assertFalse(tools['submit_company_document_task'].annotations.readOnlyHint)
            self.assertTrue(tools['submit_company_document_task'].annotations.idempotentHint)
            self.assertTrue(tools['get_crawl_task'].annotations.readOnlyHint)
            submitted = await self.call(client, 'submit_company_document_task',
                                        {'product_ids': [382], 'request_id': 'crawl-request'})
            self.assertEqual(submitted, await self.call(client, 'get_crawl_task', {'task_id': 56}))
        foreign = self.credentials.issue('B', 'person-a', 'workbuddy')
        async with self.connect(foreign, assistant=False, crawl_enabled=True) as client:
            denied = await self.call(client, 'get_crawl_task', {'task_id': 56}, error=True)
            self.assertEqual(denied['code'], 'task_not_found')

    async def test_assistant_stdio_passes_the_tenant_credential(self):
        def service(principal):
            return SimpleNamespace(list=lambda limit, offset: {
                'items': [{'conversation_id': principal.tenant_id + '-native'}],
            })

        self.url = self.start_http(None, tenant_conversations=service)
        other_token = self.credentials.issue('B', 'person-b', 'workbuddy')
        for tenant, token in (('A', self.token), ('B', other_token)):
            async with self.connect(token, tenant_assistant=True) as client:
                result = await self.call(client, 'list_insurance_conversations', {})
                self.assertEqual(result['items'], [{'conversation_id': tenant + '-native'}])

    async def test_http_to_stdio_and_new_process_resume(self):
        async with self.connect() as client:
            discovered = await client.list_tools()
            self.assertEqual({tool.name for tool in discovered.tools}, {
                'insurance_chat', 'list_insurance_conversations', 'read_insurance_conversation',
            })
            async with self.http_client('mcp-test-token') as web:
                response = await web.post('/api/insurance/chat', json={
                    'request_id': 'web-first', 'message': '试算', 'product_id': 382,
                })
            self.assertEqual(response.status_code, 200, response.text)
            first = response.json()
            handle = {'conversation_id': first['conversation_id']}
            self.assertEqual(first['result']['exit']['amount'], '1225.52')
            self.assertEqual((await self.call(client, 'read_insurance_conversation', handle))['turns'], [first])
            follow_up = dict(handle, request_id='mcp-follow-up', message='改成3000')
            second = await self.call(client, 'insurance_chat', follow_up)
            self.assertEqual(second['result']['exit']['amount'], '1838.28')
            self.assertEqual(second['conversation_id'], first['conversation_id'])

        async with self.connect() as client:
            self.assertEqual(await self.call(client, 'insurance_chat', follow_up), second)
            self.assertEqual(len(self.runner.calls), 2)
            third = await self.call(client, 'insurance_chat', dict(handle, request_id='new-process', message='改成1岁'))
            self.assertIsNone(third['result']['exit']['amount'])
            self.assertIn('投保年龄超出现价模型已验证范围', third['gaps'])
            listed = await self.call(client, 'list_insurance_conversations', {'limit': 1, 'offset': 0})
            self.assertEqual(listed['items'][0]['conversation_id'], first['conversation_id'])

        async with self.http_client('mcp-test-token') as web:
            response = await web.get('/api/insurance/conversations/' + first['conversation_id'])
        self.assertEqual(response.json()['turns'], [first, second, third])

    async def test_default_business_stdio_without_gateway(self):
        before = self.conversations.path.read_bytes()
        await self.check_business_reads()
        self.assertTrue(self.conversations.path.read_bytes() == before)
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(self.runner.transcripts, {})

    async def test_public_dividend_queries_via_http_and_stdio(self):
        self.products = DividendProducts()
        self.url = self.start_http(None, company_service=companies(), dividend_history=HistoryFixture())
        calls = (
            ('get_insurance_product_dividend_history', PRODUCT_PATH.format(1), {'product_id': 1}, {}),
            ('get_insurance_series_dividend_history', SERIES_PATH,
             {'company_id': COMPANY_ID, 'series_name': SERIES}, {'series_name': SERIES}),
            ('get_insurance_company_dividend_summary', SUMMARY_PATH,
             {'company_id': COMPANY_ID, 'report_year': 2025}, {'report_year': 2025}),
        )
        foreign = self.credentials.issue('B', 'person-b', 'workbuddy')
        async with self.http_client(foreign) as api, self.connect(assistant=False) as client:
            for name, path, arguments, params in calls:
                response = await api.get(path, params=params)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json(), await self.call(client, name, arguments))
                self.assertEqual((await api.get(path, params=dict(params, tenant_id='A'))).status_code, 403)
                denied = await self.call(client, name, dict(arguments, tenant_id='B'), error=True)
                self.assertEqual(denied['code'], 'validation_error')
            self.assertEqual((await api.get('/api/dividends/disclosures')).status_code, 403)
        async with self.http_client('invalid-token') as api:
            self.assertEqual((await api.get(PRODUCT_PATH.format(1))).status_code, 401)
        self.credentials.revoke('B', 'workbuddy')
        async with self.connect(foreign, assistant=False) as client:
            denied = await self.call(client, calls[0][0], {'product_id': 1}, error=True)
            self.assertEqual(denied['code'], 'unauthorized')

    async def test_company_materials_read_via_http_and_stdio(self):
        products, documents, tasks, history = query_services()
        history.snapshots.extend(chinalife_snapshots(company_id=COMPANY_ID, product_id=None, name=OFFICIAL_NAME))
        service = CompanyMaterials(companies(), products, documents, tasks, history)
        self.url = self.start_http(self.conversations, company_materials=service)
        scope = {'categories': ['product_catalog', 'dividend'], 'receipt_id': 4}
        async with self.http_client(self.token) as http, self.connect(assistant=False) as client:
            response = await http.get(MATERIALS_PATH, params=scope)
            self.assertEqual(response.status_code, 200, response.text)
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            self.assertTrue(tools['get_insurance_company_materials'].annotations.readOnlyHint)
            result = await self.call(client, 'get_insurance_company_materials', {
                'company_id': COMPANY_ID, 'query': scope,
            })
            self.assertEqual(result, response.json())
            self.assertEqual(result['receipt']['task_id'], 4)
            self.assertTrue(any(item['snapshot_id'] == 11 for item in result['citations']
                                if item['category'] == 'dividend'))
            query = {'official_product_name': OFFICIAL_NAME, 'report_year': 2025}
            named = await self.call(client, 'get_insurance_company_materials', {
                'company_id': COMPANY_ID, 'query': query,
            })
            selected = await http.get(MATERIALS_PATH, params=query)
            self.assertEqual(selected.status_code, 200, selected.text)
            self.assertEqual(named, selected.json())
            self.assertTrue(named['coverage']['official_product_match']['has_retained_result'])
            observation, = named['coverage']['scopes'][0]['items']
            self.assertEqual(observation['evidence']['rate']['percent'], '118')
            missing = await self.call(client, 'get_insurance_company_materials', {
                'company_id': 72, 'query': scope,
            }, error=True)
            self.assertEqual(missing['code'], 'not_found')

    async def test_company_lookup_over_business_mcp(self):
        products, documents, tasks, history = query_services()
        profile = profile_fixture(fact_row(1, COMPANY_ID, 'identifier',
                                           {'namespace': 'nfra_legal_entity', 'code': '000037'},
                                           observedOn='2025-12-31'))
        service = CompanyMaterials(companies(), products, documents, tasks, history, profile=profile)
        self.url = self.start_http(self.conversations, company_materials=service)
        query = {'code': '000037', 'as_of': '2026-01-15'}
        async with self.http_client(self.token) as http, self.connect(assistant=False) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            self.assertTrue(tools['find_insurance_companies'].annotations.readOnlyHint)
            response = await http.get(LOOKUP, params=query)
            self.assertEqual(response.status_code, 200, response.text)
            result = await self.call(client, 'find_insurance_companies', {'query': query})
            self.assertEqual(result, response.json())
            company, = result['candidates']
            self.assertEqual(company['company_id'], COMPANY_ID)
            self.assertEqual(company['matches'][0]['temporal_status'], 'prior_observation')

    async def test_chinalife_dividends_match_http_over_business_mcp(self):
        products, documents, tasks, history = query_services()
        history.snapshots.extend(chinalife_snapshots(company_id=72, product_id=5))
        original_list = products.list_catalog_products
        products.list_catalog_products = lambda cid, **kwargs: (
            [dict(item, name='国寿选项') for item in original_list(cid, product_id=5)]
            if cid == 72 else original_list(cid, **kwargs)
        )
        self.products = products
        service = CompanyMaterials(companies(), products, documents, tasks, history)
        self.url = self.start_http(None, company_service=companies(), dividend_history=history,
                                   company_materials=service)
        query = {'view': 'dossier', 'product_id': 5, 'dividend_snapshot_id': 22}
        cases = (
            ('get_insurance_company_dividend_summary', '/api/insurance/companies/72/dividends/summary',
             {'company_id': 72, 'report_year': 2025}, {'report_year': 2025}),
            ('get_insurance_product_dividend_history', PRODUCT_PATH.format(5),
             {'product_id': 5, 'snapshot_id': 22}, {'snapshot_id': 22}),
            ('get_insurance_company_materials', '/api/insurance/companies/72/materials',
             {'company_id': 72, 'query': query}, query),
        )
        async with self.http_client(self.token) as http, self.connect(assistant=False) as client:
            for name, path, arguments, params in cases:
                result = await self.call(client, name, arguments)
                response = await http.get(path, params=params)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(result, response.json())
                if name == 'get_insurance_company_dividend_summary':
                    group, = [group for group in result['groups'] if group['kind'] == 'dividend']
                    self.assertEqual(group['mean_percent'], '118')
                elif name == 'get_insurance_product_dividend_history':
                    self.assertEqual(result['disclosures'][0]['snapshot_id'], 22)
                else:
                    self.assertEqual(result['dividend_statistics']['cumulative_disclosures'][0]['period_start_year'], 2013)

    async def test_company_dossier_scope_matches_http_over_business_mcp(self):
        products, documents, tasks, history = query_services()
        service = CompanyMaterials(companies(), products, documents, tasks, history)
        self.url = self.start_http(self.conversations, company_materials=service)
        query = {'view': 'dossier', 'as_of': '2025-12-31', 'product_id': 1,
                 'institution_key': '00003701', 'start_period': '2026-Q1', 'end_period': '2026-Q2', 'start_year': 2025, 'end_year': 2025}
        async with self.http_client(self.token) as http, self.connect(assistant=False) as client:
            response = await http.get(MATERIALS_PATH, params=query)
            self.assertEqual(response.status_code, 200, response.text)
            result = await self.call(client, 'get_insurance_company_materials', {
                'company_id': COMPANY_ID, 'query': query,
            })
            self.assertEqual(result, response.json())
            self.assertEqual(result['profile']['asOf'], query['as_of'])
            self.assertEqual(set(result['profile']['coverage']), {'institution', 'institution_event'})
            self.assertEqual([row['period'] for row in result['quarters']], ['2026-Q1', '2026-Q2'])
            self.assertEqual(result['dividend_statistics']['years'], [{'report_year': 2025, 'status': 'observed'}])
            without_filters = await self.call(client, 'get_insurance_company_materials', {
                'company_id': COMPANY_ID, 'query': {'view': 'dossier'},
            })
            self.assertIn('quarters', without_filters)
            self.assertTrue(without_filters['dividend_statistics']['groups'])

    async def test_company_dossier_partial_status_survives_business_mcp(self):
        products, documents, tasks, _ = query_services()

        def unavailable_profile(*args, **kwargs):
            raise CompanyProfileUnavailable()

        service = CompanyMaterials(companies(), products, documents, tasks, None,
                                   profile=SimpleNamespace(read=unavailable_profile))
        self.url = self.start_http(self.conversations, company_materials=service)
        async with self.http_client(self.token) as http, self.connect(assistant=False) as client:
            for query in ({}, {'view': 'dossier'}):
                response = await http.get(MATERIALS_PATH, params=query)
                self.assertEqual(response.status_code, 200, response.text)
                result = await self.call(client, 'get_insurance_company_materials', {
                    'company_id': COMPANY_ID, 'query': query,
                })
                self.assertEqual(result, response.json())
                self.assertTrue(result['product_archive']['series'])
                if query:
                    self.assertEqual(result['profile']['code'], 'company_profile_unavailable')
                    self.assertEqual(result['dividend_statistics']['code'], 'dividend_history_unavailable')
                else:
                    scope, = [scope for scope in result['coverage']['scopes'] if scope['category'] == 'dividend']
                    self.assertEqual(scope['code'], 'dividend_history_unavailable')

    async def test_company_product_distribution_via_http_and_stdio(self):
        stamp = '2026-11-28T14:00:00.000Z'
        base = dict(companyId=7, name='同名产品', categoryCode='PubNewProdTypeCode_00',
                    filingNumber=None, statusFetchedAt=stamp)
        rows = [
            dict(base, id=382, salesStatus='off_sale', confirmedSalesStatus='on_sale', confirmedAt=stamp),
            dict(base, id=383, salesStatus='stopped'),
            dict(base, id=384, salesStatus='other', categoryCode='unmapped'),
        ]
        reviews = {7: 2, 8: 4}
        self.url = self.start_http(None, review_service=SimpleNamespace(
            count_pending_product_identities=lambda company_id: reviews.get(company_id, 0)))
        path = '/api/insurance/products/distribution'
        args = {'company_id': 7}
        def list_products(*, company_id=None, q=None, limit=None):
            matches = rows if company_id in (None, 7) else []
            return matches[:limit]

        with patch.object(self.products, 'list', side_effect=list_products) as product_list:
            async with self.http_client(self.token) as api:
                response = await api.get(path, params=args)
                self.assertEqual(response.status_code, 200, response.text)
                report = response.json()
                self.assertEqual(report['company_id'], 7)
                self.assertEqual(report['source'], 'product_master')
                self.assertEqual(report['catalog_coverage'], 'not_assessed')
                self.assertTrue(report['observed_at'].endswith('Z'))
                self.assertEqual(report['pending_identity_review_count'], 2)
                self.assertEqual(report['total_products'], 3)
                product_list.assert_called_once_with(company_id=7)
                cells = {(cell['category_code'], cell['sales_status']): cell for cell in report['cells']}
                self.assertEqual({key: [p['product_id'] for p in cell['products']] for key, cell in cells.items()}, {
                    ('PubNewProdTypeCode_00', 'on_sale'): [382],
                    ('PubNewProdTypeCode_00', 'off_sale'): [383],
                    (None, 'unknown'): [384],
                })
                for cell in cells.values():
                    self.assertEqual(cell['count'], len(cell['products']))
                product = cells['PubNewProdTypeCode_00', 'on_sale']['products'][0]
                self.assertEqual((product['status_fetched_at'], product['confirmed_at'], product['sales_status']),
                                 (stamp, stamp, 'on_sale'))
                detail = await api.get('/api/insurance/products/382')
                self.assertEqual(detail.status_code, 200, detail.text)
                self.assertEqual((detail.json()['product_id'], detail.json()['filing_number']), (382, None))
                for status in ('on_sale', 'off_sale', 'unknown'):
                    params = dict(args, sales_status=status)
                    selected = (await api.get(path, params=params)).json()
                    self.assertEqual(selected['total_products'], 1)
                    self.assertEqual(selected['cells'], [cell for cell in report['cells'] if cell['sales_status'] == status])
                    self.assertEqual(selected['pending_identity_review_count'], 2)
                self.assertEqual((await api.get(path, params={'company_id': 8})).json()['total_products'], 0)
                self.assertEqual((await api.get(path, params=dict(args, tenant_id='B'))).status_code, 403)
            async with self.http_client('invalid-token') as api:
                self.assertEqual((await api.get(path, params=args)).status_code, 401)
            async with self.connect(assistant=False) as client:
                mcp_report = await self.call(client, 'get_insurance_product_distribution', args)
                self.assertTrue(mcp_report['observed_at'].endswith('Z'))
                mcp_report.pop('observed_at')
                report.pop('observed_at')
                self.assertEqual(mcp_report, report)

    async def check_business_reads(self):
        async with self.connect(assistant=False) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            self.assertEqual(set(tools), {
                'get_insurance_identity', 'search_insurance_products', 'get_insurance_product',
                'get_insurance_product_distribution', 'find_insurance_companies',
                'get_insurance_product_dividend_history', 'get_insurance_series_dividend_history',
                'get_insurance_company_dividend_summary', 'get_insurance_company_materials',
                'diagnose_product_materials', 'read_product_document', 'calculate_insurance_premium',
                'query_insurance_years', 'insurance_illustration', 'calculate_insurance_benefits',
                'get_insurance_benefit_requirements',
                'create_insurance_case', 'list_insurance_cases', 'read_insurance_case', 'update_insurance_case',
                'save_insurance_result', 'read_insurance_result', 'search_insurance_scripts',
            })
            self.assertTrue(all(tool.outputSchema and tool.outputSchema['type'] == 'object' for tool in tools.values()))
            self.assertEqual({name for name, tool in tools.items() if not tool.annotations.readOnlyHint}, {
                'create_insurance_case', 'update_insurance_case', 'save_insurance_result',
            })
            self.assertTrue(all(tool.annotations.idempotentHint for tool in tools.values()
                                if not tool.annotations.readOnlyHint))
            identity = await self.call(client, 'get_insurance_identity', {})
            self.assertEqual((identity['tenant_id'], identity['principal_id'], identity['client_id']),
                             ('A', 'person-a', 'workbuddy'))
            search = await self.call(client, 'search_insurance_products', {'query': '同名', 'limit': 1})
            self.assertEqual([item['product_id'] for item in search['items']], [382])
            with patch.object(self.products, 'list', return_value=[]) as search_products:
                filtered = await self.call(client, 'search_insurance_products', {
                    'query': '同名', 'limit': 2, 'offset': 4, 'company_id': 7, 'status': 'on_sale',
                })
                self.assertEqual(filtered, {'items': []})
                search_products.assert_called_once_with(q='同名', limit=2, offset=4, company_id=7, status='on_sale')
            product = await self.call(client, 'get_insurance_product', {'product_id': 382})
            self.assertEqual((product['product_id'], product['filing_number']), (382, '382'))
            materials = await self.call(client, 'diagnose_product_materials', {'product_id': 382})
            self.assertEqual(materials['historical_documents'][0]['document_id'], 52)
            request = dict(document_id=52, page=1, section='1.2')
            document = await self.call(client, 'read_product_document', dict(product_id=382, request=request))
            self.assertEqual(document['source_sha256'], self.documents.digest)
            self.assertIn('No payment for the excluded events.', document['chunks'][0]['raw_text'])
            outside = await self.call(client, 'read_product_document', dict(product_id=383, request=request), error=True)
            self.assertEqual(outside['code'], 'document_outside_product')
            for output in (identity, search, product, materials, document):
                self.assertNotIn('answer', output)

    async def test_benefit_discovery_via_sdk_matches_business_http(self):
        rows, registry = benefit_fixture()
        for item in [*rows, *registry['bindings'], *registry['settlements']]:
            item['product_id'] = 382
        path = '/api/products/382/illustration/benefits/schema'
        tool = 'get_insurance_benefit_requirements'
        with (patch.object(self, 'snapshot', return_value=dict(formulas=rows, rates=[])) as read_snapshot,
              patch('baoxian_api.benefits._registry', return_value=registry)):
            async with self.http_client(self.token) as http:
                denied = await http.get(path, params={'tenant_id': 'B'})
                self.assertEqual(denied.status_code, 403)
                read_snapshot.assert_not_called()
                expected = await http.get(path, params={'group_keys': GROUP})
                self.assertEqual(expected.status_code, 200, expected.text)
            async with self.connect(assistant=False) as client:
                result = await self.call(client, tool, {'product_id': 382, 'group_keys': [GROUP]})
                self.assertEqual(result, expected.json())
                self.assertEqual(result['groups'][0]['components'][0]['status'], 'verified')
                unbound = await self.call(client, tool, {'product_id': 383})
                self.assertEqual(unbound['status'], 'not_bound')
                missing = await self.call(client, tool, {'product_id': 99}, error=True)
                self.assertEqual(missing['code'], 'not_found')
                self.credentials.revoke('A', 'workbuddy')
                unauthorized = await self.call(client, tool, {'product_id': 382}, error=True)
                self.assertEqual(unauthorized['code'], 'unauthorized')

    async def test_business_calculation_matches_http_and_hermes_projection(self):
        await self.check_business_calculations()

    async def test_business_calculation_issue_schema(self):
        async with self.connect(assistant=False) as client:
            schemas = {tool.name: tool.outputSchema for tool in (await client.list_tools()).tools}
        for name, required in (('calculate_insurance_premium', True),
                               ('query_insurance_years', False),
                               ('insurance_illustration', False)):
            with self.subTest(tool=name):
                schema = schemas[name]
                self.assertIn('issue', schema['properties'])
                self.assertEqual({variant['type'] for variant in schema['properties']['issue']['anyOf']},
                                 {'string', 'null'})
                self.assertEqual('issue' in schema['required'], required)
        self.assertEqual(set(schemas['calculate_insurance_premium']['required']), {
            'product_id', 'conditions', 'status', 'missing', 'annual_premium', 'basic_amount',
            'total_premium', 'issue', 'rate_conversion',
        })

    async def test_case_created_via_mcp_is_shared_with_same_owner_web_client(self):
        web_token = self.credentials.issue('A', 'person-a', 'web')
        async with self.connect(assistant=False) as client, self.http_client(web_token) as web:
            args = dict(product_id=382, conditions=dict(age=0, annual_premium='2000'), request_id='new-case')
            case = await self.call(client, 'create_insurance_case', args)
            self.assertEqual(case['revision'], 1)
            self.assertEqual(await self.call(client, 'create_insurance_case', args), case)
            self.assertEqual(await self.call(client, 'read_insurance_case', {'case_id': case['case_id']}), case)
            read = await web.get('/api/insurance/cases/' + case['case_id'])
            self.assertEqual(read.status_code, 200, read.text)
            self.assertEqual(read.json(), case)
            listed = await web.get('/api/insurance/cases')
            self.assertEqual(listed.json(), {'items': [case]})

    async def test_saved_cash_values_keep_engine_precision_only_in_sqlite(self):
        async with self.http_client(self.token) as api:
            created = await api.post('/api/insurance/cases', json={
                'product_id': 382, 'request_id': 'precision-case',
                'conditions': dict(age=0, sex='male', payment_years=1, annual_premium='2000',
                                   scenario='surrender', exit_year=1),
            })
            self.assertEqual(created.status_code, 200, created.text)
            case_id = created.json()['case_id']
            for calculation, year_field, visible_amounts in (
                (dict(kind='full'), 'policy_year', {1: '1225.5'}),
                (dict(kind='years', years=[1, 0], metrics=['cash_value']), 'year', {1: '1225.5', 0: '1225.5'}),
                (dict(kind='years', years=[1], metrics=['premium']), 'year', {}),
            ):
                with self.subTest(calculation=calculation):
                    args = dict(case_id=case_id, revision=1, calculation=calculation,
                                request_id=f'precision-{len(visible_amounts)}')
                    response = await api.post('/api/insurance/results', json=args)
                    self.assertEqual(response.status_code, 200, response.text)
                    saved = response.json()
                    self.assertEqual(saved['result']['exit']['amount'], '1225.5')
                    self.assertEqual({row[year_field]: row['cash_value'] for row in saved['result']['rows']
                                      if 'cash_value' in row}, visible_amounts)
                    self.assertNotIn('exact_cash_values', saved)
                    result_path = '/api/insurance/results/' + saved['result_id']
                    self.assertEqual((await api.get(result_path)).json(), saved)
                    self.assertEqual((await api.post('/api/insurance/results', json=args)).json(), saved)
                    with closing(sqlite3.connect(self.directory / 'quotes.sqlite3')) as db:
                        row, = db.execute('SELECT payload FROM quote_results WHERE result_id = ?',
                                          (saved['result_id'],)).fetchone()
                        archived = json.loads(row)
                    self.assertEqual(archived.pop('exact_cash_values', None), {
                        'encoding': 'decimal-string',
                        'rows': [dict(year=year, cash_value='1225.52') for year in visible_amounts],
                        'surrender_exit': dict(year=1, amount='1225.52'),
                    })
                    self.assertEqual(archived, saved)
                    if calculation['kind'] == 'full':
                        # Reproduce a saved payload from before the optional precision field existed.
                        with closing(sqlite3.connect(self.directory / 'quotes.sqlite3')) as db, db:
                            db.execute('UPDATE quote_results SET payload = ? WHERE result_id = ?',
                                       (json.dumps(archived), saved['result_id']))
                        with patch.object(self, 'snapshot') as reader:
                            self.assertEqual((await api.get(result_path)).json(), saved)
                            self.assertEqual((await api.post('/api/insurance/results', json=args)).json(), saved)
                            reader.assert_not_called()

    async def test_quote_revisions_and_saved_results_survive_restart_and_data_changes(self):
        web_token = self.credentials.issue('A', 'person-a', 'web')
        initial = dict(age=0, sex='male', payment_years=1, annual_premium='2000')
        async with self.connect(assistant=False) as client, self.http_client(web_token) as web:
            case = await self.call(client, 'create_insurance_case', {
                'product_id': 382, 'conditions': initial, 'request_id': 'case',
            })
            ref = dict(case_id=case['case_id'], revision=1)
            update_path = '/api/insurance/cases/' + case['case_id']
            payload = dict(expected_revision=1, product_id=382, conditions={'annual_premium': '3000'})
            before = (self.directory / 'quotes.sqlite3').read_bytes()
            for tool, kind, explicit, options in (
                ('calculate_insurance_premium', 'premium', {'conditions': initial}, {}),
                ('query_insurance_years', 'years', {'query': dict(initial, years=[0, 1], metrics=['cash_value'])},
                 dict(years=[0, 1], metrics=['cash_value'])),
                ('insurance_illustration', 'full', {'conditions': initial}, {}),
            ):
                case_output = await self.call(client, tool, dict(ref, **options))
                self.assertEqual(case_output, await self.call(client, tool, dict(product_id=382, **explicit)))
                http = await web.post('/api/insurance/case-calculations',
                                      json=dict(ref, calculation=dict(kind=kind, **options)))
                self.assertEqual(http.json(), case_output)
            self.assertEqual((self.directory / 'quotes.sqlite3').read_bytes(), before)

            save = dict(ref, calculation={'kind': 'full'}, request_id='save')
            saved = await self.call(client, 'save_insurance_result', save)
            self.assertEqual(saved['result']['rows'][0]['cash_value'], '1225.5')
            self.assertEqual(saved['result']['basic_amount'], '5000')
            self.assertEqual(saved['data_version']['rate_source']['artifact_id'], 9)
            self.assertEqual(saved['data_version']['cash_value_source']['formula_id'], RULE['id'])
            self.assertRegex(saved['data_version']['engine_sha256'], r'^[a-f0-9]{64}$')
            self.assertRegex(saved['data_version']['snapshot_sha256'], r'^[a-f0-9]{64}$')
            http_saved = await web.get('/api/insurance/results/' + saved['result_id'])
            self.assertEqual(http_saved.json(), saved)

            submit = [dict(payload, request_id=f'update-{i}', conditions={'annual_premium': str(amount)})
                      for i, amount in enumerate((3000, 4000))]
            replies = await asyncio.gather(*(web.put(update_path, json=data) for data in submit))
            self.assertEqual(sorted(reply.status_code for reply in replies), [200, 409])
            winner = next(i for i, reply in enumerate(replies) if reply.status_code == 200)
            committed = replies[winner].json()
            conflict = next(reply.json() for reply in replies if reply.status_code == 409)
            self.assertEqual((conflict['code'], conflict['current_revision']), ('revision_conflict', 2))
            self.assertEqual(committed['revision'], 2)
            self.assertIsNone(committed['conditions']['age'])
            self.assertEqual((await web.put(update_path, json=submit[winner])).json(), committed)
            changed_request = await web.put(update_path, json=dict(submit[winner], product_id=383))
            self.assertEqual((changed_request.status_code, changed_request.json()['code']), (409, 'request_conflict'))
            third = await self.call(client, 'update_insurance_case', dict(
                case_id=case['case_id'], expected_revision=2, product_id=383,
                conditions={}, request_id='switch-product',
            ))
            self.assertEqual((third['revision'], third['product_id'], third['conditions']['annual_premium']),
                             (3, 383, None))

        self.stop_http(*self.http_server)
        original_snapshot = self.snapshot

        def changed_snapshot(product_id):
            snapshot = deepcopy(original_snapshot(product_id))
            snapshot['rates'][0]['artifact_id'] = 10
            snapshot['rates'][0]['result']['observations'][0]['value'] = '3000'
            return snapshot

        with patch.object(self, 'snapshot', side_effect=changed_snapshot) as reader:
            self.url = self.start_http(self.conversations)
            async with self.connect(assistant=False) as client:
                history = await self.call(client, 'read_insurance_case', ref)
                self.assertEqual(history, case)
                listed = await self.call(client, 'list_insurance_cases', {})
                self.assertEqual(listed, {'items': [third]})
                self.assertEqual(await self.call(client, 'read_insurance_result', {
                    'result_id': saved['result_id'],
                }), saved)
                self.assertEqual(await self.call(client, 'save_insurance_result', save), saved)
                reader.assert_not_called()
                changed = await self.call(client, 'save_insurance_result', dict(save, request_id='save-again'))
                self.assertEqual(changed['revision'], 1)
                self.assertEqual(changed['conditions'], case['conditions'])
                self.assertEqual(changed['result']['basic_amount'], '6000')
                self.assertEqual(changed['data_version']['rate_source']['artifact_id'], 10)
                self.assertNotEqual(changed['data_version']['snapshot_sha256'], saved['data_version']['snapshot_sha256'])
        self.assertEqual(self.runner.calls, [])

    async def test_quote_scope_validation_and_concurrent_save(self):
        a2 = self.credentials.issue('A', 'person-a', 'web')
        b = self.credentials.issue('B', 'person-a', 'workbuddy')
        other_owner = self.credentials.issue('A', 'other-person', 'other-client')
        case_input = dict(product_id=382, conditions=dict(age=0), request_id='shared-key')
        async with self.http_client(self.token) as api:
            case = (await api.post('/api/insurance/cases', json=case_input)).json()
            case_path = '/api/insurance/cases/' + case['case_id']
            data = dict(case_id=case['case_id'], revision=1, calculation={'kind': 'premium'}, request_id='shared-key')
            snapshot = self.snapshot
            both_readers = Barrier(2, timeout=8)

            def concurrent_snapshot(product_id):
                both_readers.wait()
                return snapshot(product_id)

            with patch.object(self, 'snapshot', side_effect=concurrent_snapshot):
                replies = await asyncio.gather(*(api.post('/api/insurance/results', json=data) for _ in range(2)))
            self.assertEqual([reply.status_code for reply in replies], [200, 200])
            saved = replies[0].json()
            self.assertEqual(replies[1].json(), saved)
            with closing(sqlite3.connect(self.directory / 'quotes.sqlite3')) as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM quote_results').fetchone()[0], 1)
            result_path = '/api/insurance/results/' + saved['result_id']
            for token in (b, other_owner):
                headers = {'Authorization': f'Bearer {token}'}
                self.assertEqual((await api.get('/api/insurance/cases', headers=headers)).json(), {'items': []})
                for method, path, payload in (
                    ('GET', case_path, None), ('GET', result_path, None),
                    ('PUT', case_path, dict(case_input, expected_revision=1)),
                    ('POST', '/api/insurance/results', data),
                    ('POST', '/api/insurance/case-calculations', {k: v for k, v in data.items() if k != 'request_id'}),
                ):
                    denied = await api.request(method, path, json=payload, headers=headers)
                    self.assertEqual(denied.status_code, 404, denied.text)

            conflicting = await api.post('/api/insurance/results', json=dict(data, calculation={'kind': 'full'}))
            self.assertEqual((conflicting.status_code, conflicting.json()['code']), (409, 'request_conflict'))
            conflicting_case = await api.post('/api/insurance/cases', json=dict(case_input, product_id=383))
            self.assertEqual((conflicting_case.status_code, conflicting_case.json()['code']), (409, 'request_conflict'))
            for path, invalid in (
                ('/api/insurance/cases', dict(case_input, tenant_id='B')),
                ('/api/insurance/cases', dict(case_input, conditions={'age': '12'})),
                ('/api/insurance/case-calculations', dict(data, product_id=383)),
                ('/api/insurance/results', dict(data, revision='1')),
                ('/api/insurance/results', dict(data, calculation={'kind': 'years'})),
                ('/api/insurance/results', dict(data, result={'annual_premium': '1'})),
            ):
                reply = await api.post(path, json=invalid)
                self.assertEqual((reply.status_code, reply.json()['code']), (400, 'validation_error'))
            self.assertEqual((await api.post('/api/insurance/results', content='{malformed')).status_code, 400)
            self.assertEqual((await api.get(case_path, params={'tenant_id': 'B'})).status_code, 403)
            self.assertEqual((await api.get(case_path, headers={'Authorization': 'Bearer mcp-test-token'})).status_code, 403)

        async with self.connect(b, assistant=False) as client:
            self.assertEqual(await self.call(client, 'list_insurance_cases', {}), {'items': []})
            self.assertEqual((await self.call(client, 'read_insurance_result',
                                             {'result_id': saved['result_id']}, error=True))['code'], 'result_not_found')
            new = await self.call(client, 'create_insurance_case', case_input)
            self.assertNotEqual(new['case_id'], case['case_id'])
        async with self.connect(a2, assistant=False) as client:
            distinct = await self.call(client, 'save_insurance_result', data)
            self.assertNotEqual(distinct['result_id'], saved['result_id'])
            invalid = await self.call(client, 'calculate_insurance_premium', {
                'case_id': case['case_id'], 'revision': 1, 'product_id': 382, 'conditions': {},
            }, error=True)
            self.assertEqual(invalid['code'], 'validation_error')
        rotated = self.credentials.rotate('A', 'workbuddy')
        async with self.connect(rotated, assistant=False) as client:
            self.assertEqual(await self.call(client, 'save_insurance_result', data), saved)

    async def check_business_calculations(self):
        conditions = dict(age=0, sex='male', payment_years=1, annual_premium='2000')
        query = dict(conditions, years=[0, 1], metrics=['cash_value'])
        cases = (
            ('calculate_insurance_premium', 'premium', 'conditions', conditions),
            ('query_insurance_years', 'years', 'query', query),
            ('insurance_illustration', 'full', 'conditions', conditions),
            ('query_insurance_years', 'years', 'query', dict(query, age=1)),
        )
        async with self.connect(assistant=False) as client, self.http_client(self.token) as api:
            outputs = []
            for name, suffix, argument, data in cases:
                with self.subTest(name=name, age=data['age']):
                    result = await self.call(client, name, {'product_id': 382, argument: data})
                    direct = await api.post('/api/products/382/illustration/' + suffix, json=data)
                    self.assertEqual(direct.status_code, 200, direct.text)
                    handlers = {item['schema']['name']: item['handler'] for item in ConversationTools(
                        self.products, self.snapshot, lookup, 382, {},
                    ).definitions()}
                    self.assertEqual(result, direct.json())
                    self.assertEqual(result, await asyncio.to_thread(handlers[name], data))
                    self.assertNotIn('answer', result)
                    outputs.append(result)
            premium, years, full, missing = outputs
            self.assertEqual((premium['annual_premium'], premium['total_premium']), ('2000', '2000'))
            self.assertEqual(premium['rate_conversion']['derived_amount'], '5000')
            self.assertIsNone(premium['issue'])
            self.assertNotIn('issue', years)
            self.assertNotIn('issue', full)
            self.assertEqual(years['rows'], [{'year': 0, 'cash_value': '1225.5'}, {'year': 1, 'cash_value': '1225.5'}])
            self.assertEqual([row['policy_year'] for row in full['rows']], [1])
            self.assertEqual([row['cash_value'] for row in missing['rows']], [None, None])
            invalid = await client.call_tool('query_insurance_years', dict(product_id=382, query=conditions))
            self.assertTrue(invalid.isError)

    async def test_rate_diagnosis_agrees_with_http(self):
        _, _, snapshot = sample()
        active, = snapshot['rates']
        active['source']['product_id'] = snapshot['formulas'][0]['product_id'] = 382
        observation, = active['result']['observations']
        observation['conditions']['coverage_years'] = 10
        active['result']['observations'].append(dict(
            observation, conditions=dict(observation['conditions'], coverage_years=11),
            status='not_applicable', value=None))
        other = deepcopy(active)
        other['artifact_id'] += 1
        other['result']['observations'] = [dict(
            observation, conditions=dict(observation['conditions'], coverage_years=12, care_max_years=5))]
        snapshot['rates'].append(other)
        self.snapshot = lambda _: snapshot
        self.url = self.start_http(self.conversations, illustration_lookup=read_external)
        base = dict(age=21, sex='male', payment_years=3, basic_amount='1000')

        async with self.connect(assistant=False) as client, self.http_client(self.token) as api:
            async def check(suffix, name, argument, data):
                response = await api.post('/api/products/382/illustration/' + suffix, json=data)
                self.assertEqual(response.status_code, 200, response.text)
                result = await self.call(client, name, dict(product_id=382, **{argument: data}))
                self.assertEqual(result, response.json())
                return result

            for coverage, missing, issue in ((None, ['coverage_years'], None), (10, [], None),
                                             (11, [], 'rate_not_applicable'), (12, [], 'rate_unavailable')):
                with self.subTest(coverage=coverage):
                    data = dict(base, coverage_years=coverage)
                    years = await check('years', 'query_insurance_years', 'query',
                                        dict(data, years=[3], metrics=['premium', 'cash_value']))
                    self.assertEqual(years['missing'], missing)
                    self.assertEqual(years.get('issue'), issue)
                    self.assertEqual(years['rows'], [dict(
                        year=3, premium='200' if coverage == 10 else None,
                        cash_value='62.0' if coverage == 10 else None)])
                    self.assertEqual(years['calculation']['cash_value']['values_per_unit'][0]['amount'], '31')
                    premium = await check('premium', 'calculate_insurance_premium', 'conditions', data)
                    self.assertEqual(premium['missing'], ['care_max_years'] if coverage == 12 else missing)
                    self.assertEqual(premium['issue'], None if coverage == 12 else issue)
                    self.assertEqual(premium['annual_premium'], '200' if coverage == 10 else None)
                    self.assertEqual(premium['total_premium'], '600' if coverage == 10 else None)

            denied = dict(base, coverage_years=11, basic_amount=None, annual_premium='200')
            premium = await check('premium', 'calculate_insurance_premium', 'conditions', denied)
            self.assertEqual(premium['annual_premium'], '200')
            self.assertIsNone(premium['total_premium'])
            full = await check('full', 'insurance_illustration', 'conditions', denied)
            self.assertEqual(full['issue'], 'rate_not_applicable')
            self.assertTrue(full['rows'])
            self.assertTrue(all(row['cash_value'] is None and row['premium'] is None for row in full['rows']))

    @unittest.skipUnless(os.environ.get('BAOXIAN_TEST_HERMES_SOURCE') and os.environ.get('BAOXIAN_TEST_HERMES_DEPS'),
                         'set BAOXIAN_TEST_HERMES_SOURCE and BAOXIAN_TEST_HERMES_DEPS')
    async def test_business_tools_after_stopping_the_native_gateway(self):
        from baoxian_api.agent_runtime.gateway_client import GatewayClient
        from baoxian_api.insurance_gateway import GatewayConversationService
        from test_insurance_gateway_native import _DEPS, _PROBE, _SOURCE

        source = Path(_SOURCE)
        for file, digest in _PROBE.PINNED_FILES.items():
            self.assertEqual(_PROBE.hashlib.sha256((source / file).read_bytes()).hexdigest(), digest)
        model = self.enterContext(_PROBE.FixtureModel())
        model_thread = Thread(target=model.serve_forever, daemon=True)
        model_thread.start()
        self.addCleanup(model_thread.join, 3)
        self.addCleanup(model.shutdown)
        home = self.directory / 'test-hermes'
        probe = _PROBE.Probe(SimpleNamespace(source=source, deps=Path(_DEPS), run_dir=home,
                                             in_place=False), model)
        self.addCleanup(probe.client.close)

        def start_and_stop_gateway():
            executable = os.environ.get('BAOXIAN_TEST_HERMES_PYTHON', sys.executable)
            with patch.object(_PROBE, 'sys', SimpleNamespace(executable=executable)), probe.gateway('mt03'):
                return probe.session()

        session_id = await asyncio.to_thread(start_and_stop_gateway)
        self.assertTrue(session_id)
        with self.assertRaises(httpx.RequestError):
            await asyncio.to_thread(probe.client.get, '/health', timeout=0.5)
        native = GatewayClient(str(probe.client.base_url), probe.env['API_SERVER_KEY'], timeout=1)
        self.addCleanup(native.close)
        conversations = GatewayConversationService(self.directory / 'gateway-conversations', native)
        self.url = self.start_http(conversations)
        app_before = conversations.path.read_bytes()

        def native_counts():
            with closing(sqlite3.connect((home / 'state.db').as_uri() + '?mode=ro', uri=True)) as db:
                return tuple(db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                             for table in ('sessions', 'messages'))

        before = native_counts()
        self.assertGreaterEqual(before[0], 1)
        model_calls = len(model.calls)
        await self.check_business_reads()
        await self.check_business_calculations()
        self.assertEqual(native_counts(), before)
        self.assertEqual(len(model.calls), model_calls)
        self.assertTrue(conversations.path.read_bytes() == app_before)

    async def test_business_credentials_and_identity_overrides(self):
        for tenant, principal, client_id, token in (
            ('A', 'person-a', 'web', self.credentials.issue('A', 'person-a', 'web')),
            ('B', 'person-b', 'workbuddy', self.credentials.issue('B', 'person-b', 'workbuddy')),
        ):
            async with self.connect(token, assistant=False) as client:
                result = await self.call(client, 'get_insurance_identity', {})
                self.assertEqual((result['tenant_id'], result['principal_id'], result['client_id']),
                                 (tenant, principal, client_id))
        async with self.connect('bxclient_' + '0' * 64, assistant=False) as client:
            unauthorized = await self.call(client, 'get_insurance_product', {'product_id': 382}, error=True)
            self.assertEqual(unauthorized['code'], 'unauthorized')
        with patch('baoxian_api.client_credentials.time.time', return_value=100):
            expired = self.credentials.issue('A', 'person-a', 'expired', expires_in=60)
        async with self.connect(expired, assistant=False) as client:
            identity = await self.call(client, 'get_insurance_identity', {}, error=True)
            self.assertEqual(identity['code'], 'unauthorized')
        async with self.http_client(self.token) as api:
            spoofed = await api.get('/api/insurance/products', params={'query': '同名', 'tenant_id': 'B'})
            self.assertEqual(spoofed.status_code, 403)
            self.assertEqual((await api.get('/api/products')).status_code, 403)
            self.assertEqual((await api.get('/api/insurance/conversations')).status_code, 403)
        async with self.connect(assistant=False) as client:
            forbidden = await self.call(client, 'get_insurance_identity', {'tenant_id': 'B'}, error=True)
            self.assertEqual(forbidden['code'], 'validation_error')
            rotated = self.credentials.rotate('A', 'workbuddy')
            replaced = await self.call(client, 'get_insurance_identity', {}, error=True)
            self.assertEqual(replaced['code'], 'unauthorized')
        async with self.connect(rotated, assistant=False) as client:
            own = await self.call(client, 'get_insurance_identity', {})
            self.assertEqual((own['tenant_id'], own['principal_id'], own['client_id']), ('A', 'person-a', 'workbuddy'))
            self.credentials.revoke('A', 'workbuddy')
            revoked = await self.call(client, 'get_insurance_identity', {}, error=True)
            self.assertEqual(revoked['code'], 'unauthorized')

    async def test_http_errors_keep_codes_and_failed_turn_receipts(self):
        async with self.connect(token='wrong') as client:
            unauthorized = await self.call(client, 'list_insurance_conversations', {}, error=True)
            self.assertEqual(unauthorized['code'], 'unauthorized')

        async with self.connect() as client:
            missing = await self.call(client, 'read_insurance_conversation', {'conversation_id': 'unknown'}, error=True)
            self.assertEqual(missing['code'], 'conversation_not_found')
            invalid = await client.call_tool('insurance_chat', {'message': '试算'})
            self.assertTrue(invalid.isError)

            args = {'request_id': 'first', 'message': '试算', 'product_id': 382}
            first = await self.call(client, 'insurance_chat', args)
            conflict = await self.call(client, 'insurance_chat', dict(args, message='改成3000'), error=True)
            self.assertEqual(conflict['code'], 'request_conflict')
            failed_args = dict(conversation_id=first['conversation_id'], request_id='failure', message='timeout')
            failed = await self.call(client, 'insurance_chat', failed_args, error=True)
            self.assertEqual((failed['status'], failed['error']['code']), ('failed', 'turn_failed'))
            self.assertNotIn('private provider error', str(failed))
            self.assertEqual(await self.call(client, 'insurance_chat', failed_args, error=True), failed)
            self.assertEqual(len(self.runner.calls), 2)

    async def test_running_replay_and_busy_keep_one_history_entry(self):
        async with self.connect() as client:
            first = await self.call(client, 'insurance_chat', {
                'request_id': 'first', 'message': '试算', 'product_id': 382,
            })
            args = dict(conversation_id=first['conversation_id'], request_id='blocked', message='block')
            pending = asyncio.create_task(self.call(client, 'insurance_chat', args))
            try:
                self.assertTrue(await asyncio.to_thread(self.runner.started.wait, 4))
                running = await self.call(client, 'insurance_chat', args)
                self.assertEqual(running['status'], 'running')
                conversation_id = running['conversation_id']
                busy = await self.call(client, 'insurance_chat', {
                    'request_id': 'other', 'message': '改成3000', 'conversation_id': conversation_id,
                }, error=True)
                self.assertEqual(busy['code'], 'conversation_busy')
            finally:
                self.runner.finish.set()
                completed = await pending
            self.assertEqual(completed['turn_id'], running['turn_id'])
            history = await self.call(client, 'read_insurance_conversation', {
                'conversation_id': completed['conversation_id'],
            })
            self.assertEqual(history['turns'], [first, completed])
            self.assertEqual(len(self.runner.calls), 2)

    def test_configuration_requires_own_token_and_loopback_origin(self):
        for assistant, url, client_token, assistant_token, expected in (
            (False, 'http://192.0.2.1:3001', self.token, 'mcp-test-token', 'loopback'),
            (False, self.url, '', 'mcp-test-token', 'INSURANCE_MCP_CLIENT_TOKEN'),
            (False, self.url, 'mcp-test-token', '', 'INSURANCE_MCP_CLIENT_TOKEN'),
            (True, '', self.token, 'mcp-test-token', 'INSURANCE_ASSISTANT_MCP_BASE_URL'),
            (True, 'http://192.0.2.1:3001', self.token, 'mcp-test-token', 'loopback'),
            (True, self.url, self.token, self.token, 'INTERNAL_API_TOKEN'),
        ):
            with self.subTest(assistant=assistant, url=url, expected=expected):
                args = [sys.executable, '-m', 'baoxian_api.insurance_mcp']
                if assistant:
                    args.append('--assistant')
                result = subprocess.run(
                    args, env=dict(os.environ, INTERNAL_API_TOKEN=assistant_token,
                                   INSURANCE_MCP_CLIENT_TOKEN=client_token,
                                   INSURANCE_MCP_BASE_URL=self.url if assistant else url,
                                   INSURANCE_ASSISTANT_MCP_BASE_URL=url),
                    input=b'', capture_output=True, timeout=5,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, b'')
                self.assertIn(expected.encode(), result.stderr)
                self.assertNotIn(b'mcp-test-token', result.stderr)
                self.assertFalse(self.token.encode() in result.stderr)
