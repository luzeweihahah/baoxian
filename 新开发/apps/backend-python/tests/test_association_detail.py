import base64
import hashlib
import json
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from baoxian_api.association import AssociationGateway, decrypt_payload, encrypt_payload


FIXTURES = Path(__file__).resolve().parent / 'fixtures/association'
TAIPING = '34004360-654b-47b9-9bd1-214ace46b491'
DAJIA = 'cb2cbcee-f6c0-4880-8c92-2157a6fcffb0'
ATTACHMENT = 'd1666640-ac26-495d-b6f5-19e5f532edb1_TERMS.PDF'
PNG = (FIXTURES / 'detail-taiping-terms-p001.png').read_bytes()


def recorded(name='taiping'):
    return json.loads((FIXTURES / f'detail-{name}.json').read_bytes())


class DetailEvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_recorded_wire_requests_and_real_detail_with_homepage(self):
        from baoxian_api.association_detail import collect_association_detail

        paths = []
        async def handler(request):
            path = request.url.path
            paths.append(path)
            self.assertEqual(request.headers['authorization'], 'fixed')
            if path.endswith('/selectDetail'):
                data = json.loads(request.content)
                self.assertEqual((data['termsno'], data['uuid'], data['code'], data['captchaType']),
                                 (TAIPING, 'challenge', 'operator-input', 'math'))
                return httpx.Response(200, json={'code': 200})
            if path.endswith('/getHtmlData'):
                self.assertEqual(request.method, 'GET')
                self.assertEqual(request.url.params['termsno'], TAIPING)
                detail = recorded()
                detail.pop('termsno')  # The recorder annotated the decoded body with the request ID.
                return httpx.Response(200, json={'code': 200, 'data': encrypt_payload(json.dumps(detail))})
            self.assertTrue(path.endswith('/getPdfPage'))
            data = json.loads(decrypt_payload(json.loads(request.content)['filename']))
            self.assertEqual((data['fileType'], data['filePath'], data['pageSize']), ('03', ATTACHMENT, 1))
            return httpx.Response(200, json={'code': 200, 'totalPage': 12, 'pdf': encrypt_payload(
                base64.b64encode(PNG).decode('ascii'))})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            gateway = AssociationGateway(client, authorization_factory=lambda: 'fixed')
            with patch('baoxian_api.association_detail._ocr_lines', return_value=([
                    ('太平人寿〔2026〕终身寿险100号', .99, [[0, 0], [100, 0], [100, 30], [0, 30]])
                ], {'name': 'controlled'})):
                result = await collect_association_detail(gateway, TAIPING, verification={
                    'uuid': 'challenge', 'code': 'operator-input', 'captchaType': 'math'})
        self.assertEqual([p.rsplit('/', 1)[-1] for p in paths], ['selectDetail', 'getHtmlData', 'getPdfPage'])
        self.assertEqual(result['termsno'], TAIPING)
        self.assertEqual(result['detail']['status'], 'complete')
        self.assertEqual(result['detail']['raw']['termsVo'], recorded()['termsVo'])
        self.assertEqual(result['company']['raw'], '太平人寿保险有限公司')
        self.assertEqual({d['status'] for d in result['disclosures'].values()}, {'disclosed'})
        self.assertEqual(result['disclosures']['cash_value_table']['evidence'][0]['raw']['type'], '05')
        filing = result['filing']
        self.assertEqual((filing['status'], filing['raw']), ('verified', '太平人寿[2026]终身寿险100号'))
        self.assertEqual(filing['homepage']['sha256'], hashlib.sha256(PNG).hexdigest())
        self.assertEqual(filing['homepage']['page'], 1)

    async def test_manual_verification_required_and_failed_refresh_retains_evidence(self):
        from baoxian_api.association_detail import collect_association_detail, inspect_association_detail

        previous = inspect_association_detail(TAIPING, recorded(), source_url='https://example.test')
        calls = []
        def reject(request):
            calls.append(request.url.path)
            return httpx.Response(200, json={'code': 500, 'msg': '验证失败'})
        async with httpx.AsyncClient(transport=httpx.MockTransport(reject)) as client:
            gateway = AssociationGateway(client, site_url='https://example.test/#/index')
            manual = await collect_association_detail(gateway, TAIPING, previous=previous)
            failed = await collect_association_detail(gateway, TAIPING, previous=manual, verification={
                'uuid': 'challenge', 'code': 'wrong', 'captchaType': 'math'})
        self.assertEqual(calls, ['/sinopipi/prodtermsinfo/selectDetail'])
        self.assertEqual(manual['detail']['status'], 'manual_required')
        self.assertEqual(failed['detail']['status'], 'failed')
        self.assertEqual(failed['disclosures']['clause']['status'], 'unknown')
        self.assertEqual(failed['effective_disclosures'], previous['disclosures'])
        self.assertTrue(failed['detail']['source_url'].endswith('/#/index'))

    def test_missing_malformed_and_explicit_empty_disclosures(self):
        from baoxian_api.association_detail import inspect_association_detail

        result = inspect_association_detail(DAJIA, recorded('dajia'), source_url='https://example.test')
        self.assertEqual(result['disclosures']['cash_value_table']['status'], 'unknown')
        payload = recorded()
        payload['prodVo'].pop('base')
        payload['termsVo']['file'][0]['value'] = ''
        payload['termsVo']['file'][1]['value'] = 3
        result = inspect_association_detail(TAIPING, payload, source_url='https://example.test')
        self.assertEqual(result['detail']['status'], 'partial')
        self.assertEqual(result['filing']['status'], 'missing')
        self.assertEqual(result['disclosures']['rate_table']['status'], 'not_disclosed')
        self.assertEqual(result['disclosures']['cash_value_table']['status'], 'unknown')
        self.assertEqual(result['disclosures']['cash_value_table']['evidence'][0]['raw']['value'], 3)

    def test_conflicts_and_unreliable_ocr_preserve_candidates(self):
        from baoxian_api.association_detail import TermsHomepage, inspect_association_detail

        homepage = TermsHomepage(TAIPING, ATTACHMENT, 'https://example.test/preview', PNG, 'image/png')
        for score, expected in ((.99, 'conflict'), (.4, 'unreliable')):
            with self.subTest(score=score), patch('baoxian_api.association_detail._ocr_lines', return_value=([
                    ('太平人寿〔2026〕终身寿险101号', score, None)
                ], {'name': 'controlled'})):
                result = inspect_association_detail(TAIPING, recorded(), source_url='https://example.test',
                                                    homepage=homepage)
            self.assertEqual(result['filing']['status'], expected)
            self.assertEqual(result['filing']['raw'], '太平人寿[2026]终身寿险100号')
            self.assertEqual(result['filing']['candidates'][1]['raw'], '太平人寿〔2026〕终身寿险101号')

    def test_mismatched_termsno_does_not_replace_previous_snapshot(self):
        from baoxian_api.association_detail import inspect_association_detail

        previous = inspect_association_detail(TAIPING, recorded(), source_url='https://example.test')
        wrong = inspect_association_detail(TAIPING, recorded('dajia'), source_url='https://example.test',
                                           previous=previous)
        self.assertEqual(wrong['detail']['status'], 'invalid')
        self.assertEqual(wrong['detail']['reason'], 'termsno_mismatch')
        self.assertEqual(wrong['effective_disclosures'], previous['disclosures'])

    def test_native_first_page_is_preferred_and_missing_structure_can_use_homepage(self):
        from baoxian_api.association_detail import TermsHomepage, inspect_association_detail

        payload = recorded()
        payload['prodVo']['base'] = [row for row in payload['prodVo']['base']
                                    if row['name'] != '产品条款文字编码：']
        homepage = TermsHomepage(TAIPING, ATTACHMENT, 'https://example.test/preview', b'native', 'application/pdf')
        pages = [SimpleNamespace(extract_text=lambda: '备案号：太平人寿［２０２６］终身寿险１００号'),
                 SimpleNamespace(extract_text=lambda: self.fail('read past page one'))]
        with patch('pypdf.PdfReader', return_value=SimpleNamespace(pages=pages)), \
                patch('baoxian_api.association_detail._ocr_lines') as ocr:
            result = inspect_association_detail(TAIPING, payload, source_url='https://example.test',
                                                homepage=homepage)
        ocr.assert_not_called()
        self.assertEqual(result['filing']['status'], 'homepage_only')
        self.assertEqual(result['filing']['normalized'], '太平人寿[2026]终身寿险100号')
        self.assertEqual(result['filing']['homepage']['method'], 'native_text')

    def test_later_success_replaces_preserved_disclosure_by_type(self):
        from baoxian_api.association_detail import inspect_association_detail

        url = 'https://example.test/detail'
        old = inspect_association_detail(TAIPING, recorded(), source_url=url, fetched_at='2026-11-28T00:00:00Z')
        payload = recorded()
        payload['termsVo']['file'] = [{'type': '04', 'value': ''}]
        latest = inspect_association_detail(TAIPING, payload, source_url=url,
                                            fetched_at='2026-11-29T00:00:00Z', previous=old)
        effective = latest['effective_disclosures']
        self.assertEqual(effective['rate_table']['status'], 'not_disclosed')
        self.assertEqual(effective['rate_table']['evidence'][0]['fetched_at'], '2026-11-29T00:00:00Z')
        self.assertEqual(effective['cash_value_table'], old['disclosures']['cash_value_table'])

    @unittest.skipUnless(os.environ.get('BAOXIAN_OCR_MODEL_DIR'), 'requires pinned local RapidOCR weights')
    def test_real_retained_homepage_with_rapidocr(self):
        from baoxian_api.association_detail import TermsHomepage, inspect_association_detail

        url = 'https://tiaokuan.iachina.cn/#/center?data=' + TAIPING
        result = inspect_association_detail(TAIPING, recorded(), source_url=url,
                                            homepage=TermsHomepage(TAIPING, ATTACHMENT, url, PNG, 'image/png'))
        filing = result['filing']
        self.assertEqual(filing['status'], 'verified', filing)
        self.assertEqual(filing['normalized'], '太平人寿[2026]终身寿险100号')
        self.assertEqual(filing['homepage']['engine']['name'], 'rapidocr')
        self.assertEqual(filing['homepage']['sha256'],
                         '4451caba488404e30ac7578e4d2510acadb7f9b1af7e0badca8681b0eb8eb9ce')
        self.assertGreaterEqual(filing['candidates'][1]['confidence'], .95)
