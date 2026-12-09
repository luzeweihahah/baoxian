import unittest
from io import BytesIO
from unittest.mock import AsyncMock, call
from zipfile import ZipFile

import httpx
from baoxian_api.downloader import download_official_material, download_pdf
from baoxian_api.document_ingestion import DocumentIngestionService


class DocumentDownloaderTests(unittest.IsolatedAsyncioTestCase):
    async def test_workbook_is_reported_as_spreadsheet_instead_of_a_pdf_archive(self):
        body = BytesIO()
        with ZipFile(body, 'w') as archive:
            archive.writestr('[Content_Types].xml', '<Types/>')
            archive.writestr('xl/workbook.xml', '<workbook/>')
        content_type = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        transport = httpx.MockTransport(lambda request: httpx.Response(
            200, content=body.getvalue(), headers={'Content-Type': content_type}))
        async with httpx.AsyncClient(transport=transport) as client:
            result = await download_official_material('https://example.test/rates.xlsx', client=client)
        self.assertFalse(result['ok'])
        self.assertEqual(result['reason'], 'format')
        self.assertIn('电子表格', result['message'])

    async def test_ingestion_applies_material_limit_on_every_attempt(self):
        url = 'https://example.test/document.pdf'
        cancelled = {'ok': False, 'reason': 'cancelled', 'message': '已取消'}
        timeout = {'ok': False, 'reason': 'timeout', 'message': '超时'}
        limits = {'cash_value_table': 100, 'rate_table': 32, 'clause': None, 'prospectus': None}
        for kind, maximum_mib in limits.items():
            with self.subTest(kind=kind):
                download = AsyncMock(side_effect=[timeout, cancelled])
                db = 'mysql://test@localhost/test'
                service = DocumentIngestionService(db, db, None, download)
                await service.ingest_candidate(1, {'type': kind, 'downloadUrl': url}, retry_attempts=2)
                options = {'timeout_ms': 30000}
                if maximum_mib is not None:
                    options['max_bytes'] = maximum_mib * 1024 * 1024
                self.assertEqual(download.await_args_list, [call(url, **options)] * 2)

    async def test_oversized_content_length_closes_without_reading(self):
        class UnreadStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                self.fail_if_read()
                yield b'%PDF-'

            def fail_if_read(self):
                raise AssertionError('oversized response should close before reading the body')

            async def aclose(self):
                self.closed = True

        stream = UnreadStream()
        transport = httpx.MockTransport(lambda request: httpx.Response(
            200, headers={'content-length': '22000000'}, stream=stream,
        ))
        async with httpx.AsyncClient(transport=transport) as client:
            result = await download_pdf('https://example.test/large.pdf', client=client)

        self.assertTrue(stream.closed)
        self.assertEqual(result['reason'], 'too_large')
        self.assertEqual(result['maxBytes'], 20 * 1024 * 1024)
        self.assertEqual(result['declaredBytes'], 22000000)

    async def test_streaming_limit_stops_when_size_is_not_declared(self):
        class UnknownSizeStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'%PDF-'
                yield b'1234'
                raise AssertionError('stream continued past the byte limit')

        stream = UnknownSizeStream()
        transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=stream))
        async with httpx.AsyncClient(transport=transport) as client:
            result = await download_pdf('https://example.test/stream.pdf', client=client, max_bytes=8)

        self.assertEqual(result['reason'], 'too_large')
        self.assertEqual(result['maxBytes'], 8)
        self.assertEqual(result['receivedBytes'], 9)
        self.assertNotIn('declaredBytes', result)

    async def test_pdf_magic_and_final_url_are_preserved(self):
        async def handler(request):
            self.assertIn('application/pdf', request.headers['accept'])
            if request.url.path == '/old':
                return httpx.Response(302, headers={'Location': '/file.pdf'})
            return httpx.Response(200, content=b'%PDF-1.4 sample', headers={'content-type': 'application/octet-stream'})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await download_pdf('https://example.test/old', client=client)
        self.assertEqual(result, {'ok': True, 'body': b'%PDF-1.4 sample', 'contentType': 'application/octet-stream', 'finalUrl': 'https://example.test/file.pdf'})

    async def test_failure_reasons_cover_http_empty_format_size_and_timeout(self):
        samples = [
            (httpx.Response(404), 'http'),
            (httpx.Response(200, content=b''), 'empty'),
            (httpx.Response(200, content=b'<html>', headers={'content-type': 'application/pdf'}), 'format'),
            (httpx.Response(200, content=b'%PDF-too-large'), 'too_large'),
        ]
        for response, reason in samples:
            with self.subTest(reason=reason):
                async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: response)) as client:
                    result = await download_pdf('https://example.test/a', client=client, max_bytes=8)
                self.assertEqual((result['ok'], result['reason']), (False, reason))
        async def timeout(request): raise httpx.ReadTimeout('timeout', request=request)
        async with httpx.AsyncClient(transport=httpx.MockTransport(timeout)) as client:
            result = await download_pdf('https://example.test/a', client=client)
        self.assertEqual(result['reason'], 'timeout')
