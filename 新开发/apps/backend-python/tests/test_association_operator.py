import base64
import hashlib
import io
import json
import os
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import urlparse
from uuid import uuid4

import httpx
import redis.asyncio as redis

from baoxian_api.association import AssociationGateway, AssociationGatewayError, encrypt_payload
from baoxian_api.association_operator import run
from baoxian_api.companies import MySQLCompanyService
from baoxian_api.ingestion import ProductIngestionService
from baoxian_api.rate_limit import RedisDomainRateLimiter
from test_association_detail import PNG, TAIPING, recorded


class AssociationChallengeTests(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_image_encoding_fails_at_official_challenge_step(self):
        def handler(request):
            self.assertEqual((request.method, request.url.path), ('GET', '/sinopipi/captcha'))
            return httpx.Response(200, json={'code': 200, 'img': 'not base64!', 'uuid': 'secret',
                                             'captchaType': 'font'})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with self.assertRaises(AssociationGatewayError) as raised:
                await AssociationGateway(client).request_challenge()
        self.assertEqual(raised.exception.kind, 'invalid_response')


@unittest.skipUnless(os.environ.get('TEST_ASSOCIATION_OPERATOR'), 'requires isolated MySQL and Redis')
class AssociationOperatorTests(unittest.IsolatedAsyncioTestCase):
    async def test_operator_refreshes_only_the_indexed_record_and_retries_with_fresh_input(self):
        env = {
            'DATABASE_URL': os.environ['TEST_DATABASE_URL'],
            'CRAWL_DATABASE_URL': os.environ['TEST_CRAWL_DATABASE_URL'],
            'REDIS_URL': os.environ['TEST_REDIS_URL'],
        }
        self.assertEqual(urlparse(env['DATABASE_URL']).path, '/baoxian_product_test')
        self.assertEqual(urlparse(env['CRAWL_DATABASE_URL']).path, '/baoxian_crawl_test')
        self.assertEqual(urlparse(env['REDIS_URL']).path, '/1')
        ingestion = ProductIngestionService(env['DATABASE_URL'])
        marker = 'test-operator-' + uuid4().hex
        neighbor = marker + '-neighbor'
        self.assertFalse(ingestion.has_association_record(TAIPING))
        self.addCleanup(self._delete_records, env['DATABASE_URL'], marker)
        for termsno in (TAIPING, neighbor):
            ingestion.upsert({
                'sourceRecordId': termsno, 'companyName': marker, 'productName': termsno,
                'salesStatus': 'on_sale', 'sourceUrl': 'https://example.test', 'fetchedAt': '2026-11-29T00:00:00Z',
            }, {'code': 'test', 'name': 'test'})

        calls = []
        issues = 0
        answers = iter([None, 'rejected-test-answer', 'fresh-test-answer', 'partial-test-answer'])
        partial = False

        async def prompt(challenge):
            self.assertEqual(challenge.image, PNG)
            self.assertEqual(challenge.kind, 'math')
            return next(answers)

        def handler(request):
            nonlocal issues
            path = request.url.path.rsplit('/', 1)[-1]
            calls.append((request.method, path))
            if path == 'captcha':
                issues += 1
                return httpx.Response(200, json={
                    'code': 200, 'uuid': f'challenge-{issues}', 'captchaType': 'math',
                    'img': base64.b64encode(PNG).decode('ascii'),
                })
            if path == 'selectDetail':
                payload = json.loads(request.content)
                self.assertEqual(payload['termsno'], TAIPING)
                self.assertEqual(payload['uuid'], f'challenge-{issues}')
                self.assertEqual(payload['captchaType'], 'math')
                self.assertEqual(payload['code'], {
                    2: 'rejected-test-answer', 3: 'fresh-test-answer', 4: 'partial-test-answer',
                }[issues])
                if issues == 2:
                    return httpx.Response(200, json={'code': 500, 'msg': payload['code']})
                return httpx.Response(200, json={'code': 200})
            if path == 'getHtmlData':
                self.assertEqual(request.url.params['termsno'], TAIPING)
                detail = recorded('taiping')
                for field in detail['prodVo']['base']:
                    if field.get('name', '').rstrip('：:') == '公司名称':
                        field['value'] = marker
                if partial:
                    detail['termsVo'].pop('file')
                return httpx.Response(200, json={'code': 200, 'data': encrypt_payload(json.dumps(detail))})
            self.assertEqual(path, 'getPdfPage')
            return httpx.Response(200, json={'code': 200, 'pdf': encrypt_payload(base64.b64encode(PNG).decode('ascii'))})

        wait = RedisDomainRateLimiter.wait

        async def limited(limiter, host, interval):
            await wait(limiter, host, interval)

        original_client = httpx.AsyncClient
        original_redis = redis.from_url

        async def invoke(termsno):
            output = io.StringIO()
            client = original_client(transport=httpx.MockTransport(handler))
            redis_client = original_redis(env['REDIS_URL'])
            close = AsyncMock(wraps=redis_client.aclose)
            with (patch('baoxian_api.association_operator.httpx.AsyncClient', return_value=client),
                  patch('baoxian_api.association_operator.redis.from_url', return_value=redis_client),
                  patch.object(redis_client, 'aclose', close)):
                code = await run(termsno, env, prompt=prompt, out=output)
            self.assertTrue(client.is_closed)
            close.assert_awaited_once()
            return code, output.getvalue()

        with patch.object(RedisDomainRateLimiter, 'wait', autospec=True, side_effect=limited) as limiter:
            code, output = await invoke('unknown-' + marker)
            self.assertEqual(code, 1)
            self.assertIn('failed', output)
            self.assertEqual(calls, [])

            code, output = await invoke(TAIPING)
            self.assertEqual(code, 3)
            self.assertIn('manual_required', output)
            self.assertEqual(calls, [('GET', 'captcha')])
            self.assertIsNone(self._evidence(env['DATABASE_URL'], TAIPING))

            code, output = await invoke(TAIPING)
            self.assertEqual(code, 1)
            self.assertIn('failed', output)
            self.assertNotIn('rejected-test-answer', output)
            self.assertEqual(calls[-2:], [('GET', 'captcha'), ('POST', 'selectDetail')])
            failed = self._evidence(env['DATABASE_URL'], TAIPING)
            self.assertEqual(failed['latestAttempt']['attempts'], 1)
            self.assertNotRegex(json.dumps(failed), 'rejected-test-answer|challenge-2')

            code, output = await invoke(TAIPING)
            self.assertEqual(code, 0)
            self.assertIn('verified', output)
            successful = self._evidence(env['DATABASE_URL'], TAIPING)
            self.assertEqual(successful['filing']['status'], 'verified')
            self.assertEqual(successful['filing']['homepage']['sha256'], hashlib.sha256(PNG).hexdigest())

            partial = True
            code, output = await invoke(TAIPING)
            self.assertEqual(code, 2)
            self.assertIn('partial', output)
            self.assertIn('unknown=rate_table,cash_value_table,prospectus', output)
            evidence = self._evidence(env['DATABASE_URL'], TAIPING)
            self.assertEqual(evidence['latestAttempt']['status'], 'partial')
            self.assertEqual(evidence['disclosures']['rate_table'], successful['disclosures']['rate_table'])
            self.assertIsNone(self._evidence(env['DATABASE_URL'], neighbor))
            self.assertNotRegex(json.dumps(evidence), 'test-answer|challenge-[0-9]')
            self.assertNotRegex(output, 'test-answer|challenge-[0-9]')
            self.assertEqual(calls, [('GET', 'captcha'), ('GET', 'captcha'), ('POST', 'selectDetail')] +
                             [('GET', 'captcha'), ('POST', 'selectDetail'),
                              ('GET', 'getHtmlData'), ('POST', 'getPdfPage')] * 2)
            self.assertEqual(limiter.await_count, 9)
            self.assertTrue(all(call.args[1] == 'tiaokuan.iachina.cn' for call in limiter.await_args_list))

    def _evidence(self, url, termsno):
        with MySQLCompanyService(url)._connect() as connection, connection.cursor() as cursor:
            cursor.execute('SELECT detail_evidence FROM product_index_record WHERE source_key=%s',
                           ('association:' + termsno,))
            raw = cursor.fetchone()['detail_evidence']
            return json.loads(raw) if raw else None

    def _delete_records(self, url, marker):
        with MySQLCompanyService(url)._connect() as connection, connection.cursor() as cursor:
            cursor.execute('SELECT id FROM company WHERE name=%s', (marker,))
            company = cursor.fetchone()
            if company:
                for table in ('product_index_record', 'product', 'company'):
                    key = 'id' if table == 'company' else 'company_id'
                    cursor.execute(f'DELETE FROM {table} WHERE {key}=%s', (company['id'],))
