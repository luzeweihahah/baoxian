import base64
import copy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from gmssl import sm4
from baoxian_api.sun_adapter import SunLifeAdapter
from baoxian_api.official_catalog import CatalogQuery, CatalogReader
from baoxian_api.company_registry import CatalogRegistration, CompanyRegistry

FIXTURE = Path(__file__).parent / 'fixtures' / 'sun_catalog.json'


class Gateway:
    def __init__(self):
        self.data = json.loads(FIXTURE.read_text(encoding='utf8'))
        self.requests = []
        self.error = None
        self.raw_response = None

    async def fetch_page(self, url, request=None):
        self.requests.append((url, request))
        if self.error:
            raise self.error
        if self.raw_response is not None:
            return {'url': url, 'html': self.raw_response}
        if request:
            key = request['headers']['nonce'].encode()
            cipher = sm4.CryptSM4()
            cipher.set_key(key, sm4.SM4_DECRYPT)
            params = json.loads(cipher.crypt_ecb(bytes.fromhex(request['body'])))
            data = copy.deepcopy(self.data['internet' if 'internetProducts' in url else 'main'])
            if 'internetProducts' not in url:
                data['data']['records'] = data['data']['records'][params['current']-1:params['current']]
                data['data']['current'] = params['current']
                for row in data['data']['records']:
                    row['saleStatus'] = params['saleStatus']
            self.params = params
            cipher.set_key(key, sm4.SM4_ENCRYPT)
            body = json.dumps(base64.b64encode(cipher.crypt_ecb(json.dumps(data, ensure_ascii=False).encode())).decode())
        else:
            body = json.dumps(self.data['terms' if url.endswith('10002_75') else 'telephone'], ensure_ascii=False)
        return {'url': url, 'html': body, 'contentType': 'application/json'}


class SunCatalogTest(unittest.IsolatedAsyncioTestCase):
    async def test_public_protocol_rows_pagination_and_previous_versions(self):
        gateway = Gateway()
        adapter = SunLifeAdapter(gateway)
        reader = CatalogReader(adapter)
        result = await reader.walk(entry_keys={'on_sale'}, page_size=1)
        self.assertFalse(result.full_scope)
        self.assertTrue(all(c.complete for c in result.coverage), result.failures)
        self.assertEqual(len(result.rows), 3)
        current, stopped, history = result.rows
        self.assertEqual(current.ref.row_key, 'AWLV04-1')
        self.assertEqual(current.version_status, 'unknown')
        self.assertEqual([a.kind for a in current.attachments], ['clause','rate_table','cash_value_table','prospectus'])
        self.assertEqual(history.parent, stopped.ref)
        self.assertEqual(history.version_status, 'historical')
        self.assertEqual(history.version_evidence['stopTime'], '2025-09-26')
        self.assertEqual([a.kind for a in history.attachments], ['clause','prospectus'])
        self.assertIn('AWLV04-1', current.source.snapshot)
        self.assertEqual(len(gateway.requests), 2)
        self.assertEqual(gateway.params['saleStatus'], 1)
        self.assertEqual(gateway.params['riskId'], 0)
        headers = gateway.requests[0][1]['headers']
        self.assertEqual(headers['accessKey'], 'jtgw')
        self.assertTrue(headers['dataKey'].startswith('04'))

    async def test_same_product_code_and_date_do_not_merge_distinct_disclosures(self):
        gateway = Gateway()
        first, second = gateway.data['main']['data']['records']
        second['productCode'] = first['productCode']
        second['releaseTime'] = first['releaseTime']
        result = await CatalogReader(SunLifeAdapter(gateway)).walk(entry_keys={'on_sale'}, page_size=1)
        self.assertTrue(all(c.complete for c in result.coverage), result.failures)
        self.assertEqual(len({r.ref for r in result.rows if r.parent is None}), 2)

    async def test_static_channels_preserve_file_lists_and_history(self):
        adapter = SunLifeAdapter(Gateway())
        entries = {e.key:e for e in adapter.list_catalogs()}
        terms = await adapter.read_page(CatalogQuery(entries['internet_history']))
        self.assertEqual(len(terms.rows), 2)
        self.assertTrue(all(r.version_status == 'historical' for r in terms.rows))
        self.assertTrue(all(r.attachments[0].kind == 'clause' for r in terms.rows))
        self.assertEqual(terms.rows[0].raw['reportNumber'], '阳光人寿[2014]486号')
        tel = await adapter.read_page(CatalogQuery(entries['telephone']))
        self.assertEqual(len(tel.rows), 3)
        self.assertTrue(all(r.attachments[0].kind == 'other_material' for r in tel.rows))
        self.assertIn('停售', tel.rows[1].name)
        self.assertTrue(all(r.version_status == 'unknown' for r in tel.rows))

    async def test_rejections_and_invalid_responses_are_not_empty_catalogs(self):
        gateway = Gateway()
        adapter = SunLifeAdapter(gateway)
        query = CatalogQuery(adapter.list_catalogs()[0], page_size=1)
        gateway.error = RuntimeError('官网页面读取失败 HTTP 403')
        page = await adapter.read_page(query)
        self.assertEqual(page.failures[0].code, 'request_error')
        self.assertIn('403', page.failures[0].message)
        gateway.error = TimeoutError()
        page = await adapter.read_page(query)
        self.assertIn('TimeoutError', page.failures[0].message)
        gateway.error = None
        for body in ['<html>验证码</html>', '{}', '"bad base64"']:
            gateway.raw_response = body
            page = await adapter.read_page(query)
            self.assertEqual(page.failures[0].code, 'invalid_response')
            self.assertEqual(page.source.snapshot, body)

    async def test_missing_empty_invalid_and_multiple_files_are_distinct(self):
        gateway = Gateway()
        raw = gateway.data['main']['data']['records'][0]
        raw['infoList'] = [{'infoName':'条款','fileList':[{'url':''},{'url':'javascript:x'}, {'url':'/a.pdf'}, {'url':'/b.pdf'}]},
                           {'infoName':'费率表','fileList':[]}]
        adapter = SunLifeAdapter(gateway)
        page = await adapter.read_page(CatalogQuery(adapter.list_catalogs()[0], page_size=1))
        self.assertEqual([a.status for a in page.rows[0].attachments],
                         ['empty','invalid','available','available','empty','missing','missing'])
        self.assertEqual(len({a.ref_for(page.rows[0].ref) for a in page.rows[0].attachments}), 7)

    async def test_request_matches_independent_sm4_vector(self):
        gateway = Gateway()
        adapter = SunLifeAdapter(gateway)
        with patch('baoxian_api.sun_adapter.secrets.choice', return_value='A'):
            await adapter.read_page(CatalogQuery(adapter.list_catalogs()[0], page_size=1))
        # Independently calculated with OpenSSL-backed cryptography SM4/ECB,
        # PKCS7(128), key ASCII A*16 and the frontend's compact JSON payload.
        self.assertEqual(gateway.requests[0][1]['body'],
                         '2ff3caa9cc6da42e29d6ca0ec0a088589f7d957712e73d053e01db8550ca3577'
                         '2bf6a96fe9c4edca8305c5394bb0529276d3c5ef89421c7dfc44c64abc0f997b'
                         '95dbde3ebebf15520b5c173c99f83677')

    async def test_trusted_registration_isolates_group_subjects_and_domains(self):
        registry = CompanyRegistry(Gateway(), registrations=[CatalogRegistration(
            '阳光人寿保险股份有限公司', ('life.sinosig.com',), SunLifeAdapter)])
        good = {'name':'阳光人寿保险股份有限公司','officialSiteUrl':'https://life.sinosig.com/'}
        self.assertIsInstance(registry.catalog_for(good, []), SunLifeAdapter)
        for company in [dict(good, name='阳光财产保险股份有限公司'),
                        dict(good, name='阳光保险集团股份有限公司'),
                        dict(good, officialSiteUrl='https://www.sinosig.com/'),
                        dict(good, officialSiteUrl='https://life.sinosig.com.evil.example/')]:
            self.assertNotIsInstance(registry.catalog_for(company, []), SunLifeAdapter)

    async def test_repeated_source_rows_report_coverage_gap(self):
        gateway = Gateway()
        gateway.data['main']['data']['records'][1] = copy.deepcopy(gateway.data['main']['data']['records'][0])
        result = await CatalogReader(SunLifeAdapter(gateway)).walk(entry_keys={'on_sale'}, page_size=1)
        self.assertIn('repeated_page', {f.code for f in result.failures})
        self.assertFalse(result.coverage[0].complete)

    async def test_history_button_without_groups_is_explicit_gap(self):
        gateway = Gateway()
        gateway.data['main']['data']['records'][1]['previousTermsResult']['previousTerms'] = []
        adapter = SunLifeAdapter(gateway)
        page = await adapter.read_page(CatalogQuery(adapter.list_catalogs()[0], cursor=2, page_size=1))
        self.assertIn('missing_history', {f.code for f in page.failures})

    async def test_replays_independent_real_service_ciphertext(self):
        gateway = Gateway()
        vector = gateway.data['service_empty_vector']
        gateway.raw_response = vector['body']
        adapter = SunLifeAdapter(gateway)
        with patch('baoxian_api.sun_adapter.secrets.choice', side_effect=list(vector['nonce'])):
            page = await adapter.read_page(CatalogQuery(adapter.list_catalogs()[0], page_size=1))
        self.assertEqual(page.failures, ())
        self.assertEqual(page.rows, ())
        self.assertEqual(page.reported_total, 0)
        self.assertEqual(page.reported_pages, 0)

    async def test_source_product_description_alias_keeps_prospectus_kind(self):
        gateway = Gateway()
        raw = gateway.data['main']['data']['records'][0]
        raw['infoList'][-1]['infoName'] = '产品说明'
        adapter = SunLifeAdapter(gateway)
        page = await adapter.read_page(CatalogQuery(adapter.list_catalogs()[0], page_size=1))
        self.assertEqual([(a.field,a.kind,a.status) for a in page.rows[0].attachments if '说明' in a.field],
                         [('产品说明','prospectus','available')])
