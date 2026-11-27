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


class UpstreamRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_product_index_is_scoped_and_delivery_is_readable(self):
        from baoxian_api.agent_runtime.upstream import ProductScope, ProductServices, run_upstream

        products = Mock()
        products.list.return_value = [{'id': 7, 'companyId': 3, 'name': '测试产品', 'salesStatus': 'on_sale'}]
        scope = ProductScope(company={'id': 3, 'name': '友邦人寿保险有限公司'}, product_ids=(7,))

        def model(task_message, system_message, config, task_id, tools):
            functions = {tool['schema']['name']: tool['handler'] for tool in tools}
            self.assertEqual(set(functions), {
                'lookup_product_index', 'read_association_index', 'query_product_catalog',
                'acquire_product_document', 'prepare_numeric_handoff',
            })
            receipt = functions['lookup_product_index']({})
            self.assertEqual(receipt['products'], products.list.return_value)
            return {'status': 'completed', 'turn': {'final_response': '索引已核对'}, 'tool_calls': []}

        with tempfile.TemporaryDirectory() as directory, patch(
            'baoxian_api.agent_runtime.upstream.run_hermes', side_effect=model,
        ):
            output = Path(directory) / 'task'
            result = await run_upstream(
                '核对产品资料', scope=scope, task_id='test-index', provider_config={}, output_dir=output,
                product_services=ProductServices(products, Mock(), Mock(), Mock(), Mock()),
            )
            self.assertEqual(json.loads((output / result['manifestPath']).read_text(encoding='utf-8')), result)

        self.assertEqual(result['hermes']['status'], 'completed')
        self.assertEqual(result['delivery']['catalogGaps'], [{'productId': 7, 'status': 'unsearched'}])
        products.list.assert_called_once_with(company_id=3, product_id=7)

    async def test_catalog_uses_confirmed_name_and_sales_status_like_worker(self):
        from baoxian_api.agent_runtime.upstream import ProductScope, ProductServices, run_upstream

        products = Mock()
        products.list.return_value = [{
            'id': 7, 'companyId': 3, 'name': '来源原名', 'salesStatus': 'off_sale',
            'confirmedName': '核准名称', 'confirmedSalesStatus': 'on_sale',
        }]
        catalog = Mock(query_catalog=AsyncMock(return_value={
            'status': 'complete', 'queryScope': {'salesStatus': '在售', 'keyword': '核准', 'pageSize': 20,
                                                 'productIds': [7], 'pageIndex': 0},
            'totalPages': 0, 'candidates': [], 'failure': None, 'matchedProductIds': [],
        }))
        company = {'id': 3, 'name': '友邦人寿保险有限公司'}

        def model(task_message, system_message, config, task_id, tools):
            functions = {tool['schema']['name']: tool['handler'] for tool in tools}
            functions['query_product_catalog']({'sales_status': '在售', 'keyword': '核准'})
            return {'status': 'completed', 'tool_calls': []}

        with tempfile.TemporaryDirectory() as directory, patch(
            'baoxian_api.agent_runtime.upstream.run_hermes', side_effect=model,
        ):
            result = await run_upstream(
                '核对更正后的产品', scope=ProductScope(company, (7,)), task_id='corrected',
                provider_config={}, output_dir=Path(directory) / 'task',
                product_services=ProductServices(products, Mock(), catalog, Mock(), Mock()),
            )

        catalog.query_catalog.assert_awaited_once_with(
            company, [{'id': 7, 'name': '核准名称', 'salesStatus': 'on_sale'}],
            sales_status='在售', keyword='核准', page_index=0, page_size=20,
        )
        self.assertEqual(result['delivery']['catalogGaps'], [{'productId': 7, 'status': 'not_found'}])

    async def test_interrupted_disclosure_delivers_explicit_unsearched_scope(self):
        from baoxian_api.agent_runtime.upstream import DisclosureScope, run_upstream

        with tempfile.TemporaryDirectory() as directory, patch(
            'baoxian_api.agent_runtime.upstream.run_hermes',
            return_value={'status': 'interrupted', 'tool_calls': []},
        ):
            result = await run_upstream(
                '取得概况和两期偿付能力报告', scope=DisclosureScope(132, ('2026-Q2', '2026-Q3')),
                task_id='interrupted', provider_config={}, output_dir=Path(directory) / 'task',
                disclosure_gateway=Mock(),
            )
        self.assertEqual(result['hermes']['status'], 'interrupted')
        self.assertEqual(result['delivery']['coverage'], [
            {'kind': 'profile', 'status': 'unsearched'},
            {'kind': 'solvency', 'period': '2026-Q2', 'status': 'unsearched'},
            {'kind': 'solvency', 'period': '2026-Q3', 'status': 'unsearched'},
        ])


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


@unittest.skipUnless(os.getenv('BAOXIAN_UPSTREAM_SMOKE') == '1', 'requires the isolated pinned Hermes and test databases')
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
        pc.execute('INSERT INTO company (name,official_site_url) VALUES (%s,%s)', (name, 'https://www.aia.com.cn'))
        company = {'id': pc.lastrowid, 'name': name, 'officialSiteUrl': 'https://www.aia.com.cn'}
        product_ids = []
        for product, status in [('同名', 'on_sale'), ('同名', 'off_sale'), ('同名', 'disabled'),
                                ('搜完无匹配', 'off_sale'), ('停售查询失败', 'off_sale')]:
            pc.execute('INSERT INTO product (company_id,name,normalized_name,sales_status,status_fetched_at,'
                       'source_url,category_code,category_name) VALUES (%s,%s,%s,%s,UTC_TIMESTAMP(),%s,%s,%s)',
                       (company['id'], product, product, status, 'https://tiaokuan.iachina.cn/#/index', 'life', '人寿'))
            product_ids.append(pc.lastrowid)
        cc.execute("INSERT INTO crawl_task (type,status,scope,config) VALUES ('company_documents','queued',%s,%s)",
                   (json.dumps({'company': company}), json.dumps({'retryAttempts': 1, 'requestTimeoutMs': 1000})))
        task_id = cc.lastrowid

        def cleanup():
            for table in ('review_item', 'document_failure', 'document_snapshot', 'product_document_status'):
                cc.execute(f'DELETE FROM {table} WHERE task_id=%s', (task_id,))
            cc.execute('DELETE FROM crawl_task WHERE id=%s', (task_id,))
            pc.execute('DELETE FROM document WHERE product_id IN (SELECT id FROM product WHERE company_id=%s) '
                       'OR (product_id IS NULL AND download_url LIKE %s)', (company['id'], f'%/{name}/%'))
            pc.execute('DELETE FROM product WHERE company_id=%s', (company['id'],))
            pc.execute('DELETE FROM company WHERE id=%s', (company['id'],))

        self.addCleanup(cleanup)
        return product_url, crawl_url, name, company, tuple(product_ids), task_id

    async def test_product_loop_follows_catalog_receipts_and_reads_back_partial_delivery(self):
        import httpx
        from fastapi.testclient import TestClient

        from baoxian_api.agent_runtime.artifacts import TaskArtifacts
        from baoxian_api.agent_runtime.upstream import ProductScope, ProductServices, run_upstream
        from baoxian_api.aia_adapter import ENDPOINT, AiaAdapter
        from baoxian_api.app import create_app
        from baoxian_api.association import AssociationAdapter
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
        pdf = (Path(__file__).parent / 'fixtures/numeric_agent_eval/continuation.pdf').read_bytes()
        digest = '991f99ddc86c0dd5e31eee173f680420b55267953d2bd22b4566716417e8e3ab'
        origin = f'https://www.aia.com.cn/{name}/'

        class Association:
            site_url = 'https://tiaokuan.iachina.cn/#/index'

            async def list_product_page(self, category, page, page_size):
                return {'records': [{'companyName': name, 'productName': '同名', 'salesStatusRaw': '在售',
                                     'recordId': 'record-1'}], 'sourceUrl': self.site_url, 'total': 2}

        def respond(request):
            if str(request.url) == ENDPOINT:
                args = json.loads(request.content)
                index, size = (args['page'][key] for key in ('index', 'pageSize'))
                count = 2
                if args['status'] == '在售':
                    rows = [{'productName': '同名', 'productStatus': '在售', 'productItem': origin + 'terms.pdf',
                             'ratesTable': origin + 'rate.pdf', 'productInstruction': origin + 'prospectus.pdf',
                             'cashValueTable': origin + 'cash.pdf'}] if index == 0 else [{'productName': '官网独有'}]
                elif args['like'] == '搜完无匹配':
                    count, rows = 0, []
                elif index == 1:
                    return httpx.Response(503)
                else:
                    rows = [{'productName': '同名', 'productStatus': '停售', 'productItem': origin + 'old.pdf',
                             'cashValueTable': origin + 'too-big.pdf'}]
                return httpx.Response(200, json={'success': True, 'product_publish': {
                    'records': rows, 'index': index, 'pageSize': size, 'totalPage': count,
                }})
            self.assertTrue(str(request.url).startswith(origin), str(request.url))
            if request.url.path.endswith('too-big.pdf'):
                return httpx.Response(200, headers={'content-length': '80428913', 'content-type': 'application/pdf'})
            return httpx.Response(200, content=pdf, headers={'content-type': 'application/pdf'})

        def step(index, receipts):
            if index == 0:
                return [_call('index', 'read_association_index', category='life'),
                        _call('local', 'lookup_product_index'),
                        _call('on', 'query_product_catalog', sales_status='在售', page_size=1),
                        _call('off', 'query_product_catalog', sales_status='停售', page_size=1)]
            if index == 1:
                self.assertEqual(receipts['index']['products'][0]['sourceRecordId'], 'record-1')
                self.assertEqual({p['id'] for p in receipts['local']['products']}, set(ids))
                return [_call('index-next', 'read_association_index', category='life', cursor=receipts['index']['nextCursor']),
                        *[_call(f'{key}-next', 'query_product_catalog', sales_status=status, page_size=1,
                                page_index=receipts[key]['nextPageIndex']) for key, status in [('on', '在售'), ('off', '停售')]],
                        *[_call(f'{key}-{item["type"]}', 'acquire_product_document', candidate_id=item['candidateId'])
                          for key in ('on', 'off') for item in receipts[key]['candidates']]]
            if index == 2:
                self.assertEqual(receipts['off-next']['failure']['httpStatus'], 503)
                self.assertEqual(receipts['on-next']['unmatchedRows'], [{'productName': '官网独有'}])
                cash = receipts['on-cash_value_table']['candidate']['candidateId']
                return [_call('off-narrow', 'query_product_catalog', sales_status='停售', keyword='搜完无匹配'),
                        _call('handoff', 'prepare_numeric_handoff', candidate_id=cash),
                        _call('repeat', 'acquire_product_document', candidate_id=cash)]
            self.assertEqual(receipts['handoff']['status'], 'ready')
            self.assertEqual(receipts['repeat']['documentId'], receipts['handoff']['documentId'])
            return '交付在售四类资料与现金价值表交接。停售分页失败，保留下载超限和归属待确认。'

        async def wait(host, interval):
            pass

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            async def download(url, **config):
                return await download_pdf(url, client=client, **config)

            storage = MemoryStorage()
            gateway = CompanyHttpGateway(client, lambda: {'retryAttempts': 1, 'domainIntervalMs': 0,
                                                           'requestTimeoutMs': 1000}, wait)
            documents = DocumentService(product_url, crawl_url, storage)
            processor = CompanyDocumentProcessor(crawl_url, None, DocumentIngestionService(
                product_url, crawl_url, storage, download,
            ), MySQLReviewReporter(crawl_url, product_url))
            services = ProductServices(MySQLProductService(product_url, crawl_url), AssociationAdapter(Association(), 1),
                                       AiaAdapter(gateway), processor, documents)
            with _controlled_provider(step) as (config, requests):
                result = await run_upstream('获取已选产品的资料', scope=ProductScope(company, ids, ('life',), crawl_task_id),
                                            task_id='upstream-product', provider_config=config, output_dir=self.output,
                                            product_services=services)

        self.assert_delivery(result, requests, {
            'lookup_product_index', 'read_association_index', 'query_product_catalog', 'acquire_product_document',
            'prepare_numeric_handoff',
        })
        delivery = result['delivery']
        self.assertEqual(delivery['catalogGaps'], [{'productId': ids[3], 'status': 'not_found'},
                                                  {'productId': ids[4], 'status': 'query_failed'}])
        pending, = delivery['pendingAttribution']
        self.assertEqual(pending['candidate']['productIds'], list(ids[1:3]))
        self.assertEqual(pending['candidate']['sourceRef']['pageIndex'], 0)
        self.assertIsInstance(pending['reviewItemId'], int)
        failure, = delivery['downloadFailures']
        self.assertEqual(failure['reason'], 'too_large')
        self.assertIn('80428913', failure['message'])
        self.assertEqual(MySQLTaskService(crawl_url).get(crawl_task_id)['status'], 'queued')
        self.assertEqual({a['candidate']['type'] for a in delivery['acquisitions']
                          if a.get('linkedProductIds') == [ids[0]]}, {'cash_value_table', 'rate_table', 'clause', 'prospectus'})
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

        def respond(request):
            if str(request.url) in pages:
                return httpx.Response(200, content=(fixtures / pages[str(request.url)]).read_bytes(),
                                      headers={'content-type': 'text/html; charset=utf-8'})
            filename, _ = report_routes[unquote(request.url.path.rsplit('/', 1)[-1])]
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
            return '公司概况及两期偿付能力资料已取得，保留第三季度原版与更正版。'

        async def wait(host, interval):
            pass

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            gateway = CompanyHttpGateway(client, lambda: {'retryAttempts': 1, 'domainIntervalMs': 0,
                                                           'requestTimeoutMs': 1000}, wait)
            with _controlled_provider(step) as (config, requests):
                result = await run_upstream('获取友邦概况和偿付能力报告', scope=DisclosureScope(132, ('2026-Q2', '2026-Q3')),
                                            task_id='upstream-disclosure', provider_config=config, output_dir=self.output,
                                            disclosure_gateway=gateway)

        self.assert_delivery(result, requests, {'query_company_disclosures', 'acquire_company_disclosure'})
        self.assertEqual([scope['status'] for scope in result['delivery']['coverage']], ['acquired'] * 3)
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
