import json
from hashlib import sha256
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from io import BytesIO, StringIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import httpx
from pypdf import PdfWriter

from baoxian_api import catalog_acceptance
from baoxian_api.official_catalog import (
    Attachment, CatalogEntry, CatalogFailure, CatalogPage, CatalogRow, CatalogSource, ChildCatalogRef, RowRef,
)


def pdf(width, payload_size=0):
    writer = PdfWriter()
    writer.add_blank_page(width=width, height=72)
    if payload_size:
        writer.add_attachment('payload', bytes(payload_size))
    with BytesIO() as output:
        writer.write(output)
        return output.getvalue()


class ExampleSite:
    def __init__(self, gateway):
        self.gateway = gateway
        self.sale = CatalogEntry('sale', '在售', 'https://example.test/catalog', first_cursor=1)
        self.history = CatalogEntry('history', '历史', 'https://example.test/history')
        self.sale_source = CatalogSource(self.sale.url, '{"catalog":"sale"}')
        self.history_source = CatalogSource(self.history.url, '{"catalog":"history"}')
        self.parent = RowRef('sale', '1', 'current')

    def list_catalogs(self):
        return (self.sale,)

    async def read_page(self, query):
        await self.gateway.fetch_page(query.entry.url)
        if query.entry == self.sale:
            row = CatalogRow(self.parent, '当前产品', self.sale_source, (
                self.attachment('terms', '0', '/primary.pdf'),
                self.attachment('terms', '1', '/equivalent.pdf'),
                self.attachment('history', '0', '/retry.pdf'),
                Attachment('optional', '0', 'prospectus', 'empty'),
            ))
            return CatalogPage(self.sale_source, (row,), (ChildCatalogRef(self.history, self.parent),),
                               reported_total=1, reported_pages=1)
        row = CatalogRow(RowRef('history', '1', 'old'), '历史产品', self.history_source,
                         (self.attachment('terms', '0', '/primary.pdf'),),
                         parent=self.parent, version_status='historical')
        return CatalogPage(self.history_source, (row,), reported_total=1)

    @staticmethod
    def attachment(field, item_key, path):
        return Attachment(field, item_key, 'clause', 'available', path, 'https://example.test' + path)


class CatalogAcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.responses = {
            '/primary.pdf': pdf(72), '/equivalent.pdf': pdf(72), '/retry.pdf': pdf(80),
        }
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name)

    def handler(self, request):
        path = request.url.path
        self.calls.append(path)
        response = self.responses.get(path, b'{}')
        if isinstance(response, int):
            return httpx.Response(response)
        return httpx.Response(200, content=response)

    def run_cli(self, action='run', *, site=ExampleSite):
        args = [action, str(self.output)]
        if action == 'run':
            args += ['--company', 'fixture-company', '--adapter', 'fixture:adapter', '--interval-ms', '0',
                     '--attempts', '2']
        with redirect_stdout(StringIO()) as output:
            status = catalog_acceptance.main(args, adapter_factory=site, transport=httpx.MockTransport(self.handler))
        return status, json.loads(output.getvalue())

    def receipts(self):
        return [json.loads(path.read_text(encoding='utf-8')) for path in (self.output / 'receipts').glob('*.json')]

    def test_walk_and_download_resume_and_offline_readback(self):
        self.responses['/retry.pdf'] = 503
        code, report = self.run_cli()
        self.assertEqual(code, 1)
        self.assertTrue(report['catalogComplete'])
        self.assertEqual(self.calls, ['/catalog', '/history', '/primary.pdf', '/equivalent.pdf',
                                      '/retry.pdf', '/retry.pdf'])
        receipts = self.receipts()
        shared = [receipt for receipt in receipts if receipt.get('status') == 'verified']
        self.assertEqual(len(shared), 3)
        self.assertEqual(len({receipt['original']['sha256'] for receipt in shared}), 1)
        self.assertEqual({receipt['reference']['row']['catalog_key'] for receipt in shared}, {'sale', 'history'})
        self.assertEqual(len(list((self.output / 'originals').glob('*.pdf'))), 1)
        manifest = json.loads((self.output / 'manifest.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['coverage'][1]['parent']['row_key'], '1')
        self.assertEqual(len(list((self.output / 'snapshots').glob('*.txt'))), 2)

        self.responses['/retry.pdf'] = pdf(80)
        self.calls.clear()
        self.assertEqual(self.run_cli()[0], 0)
        self.assertEqual(self.calls, ['/retry.pdf'])
        self.calls.clear()
        shared_file = self.output / shared[0]['original']['path']
        shared_file.write_bytes(b'broken')
        self.assertEqual(self.run_cli('read')[0], 1)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.run_cli()[0], 0)
        self.assertEqual(self.calls, ['/primary.pdf'])
        self.assertEqual(self.run_cli('read')[0], 0)
        self.assertEqual(shared_file.read_bytes(), pdf(72))

    def test_offline_read_detects_corrupt_receipt_and_resume_restores_source(self):
        self.assertEqual(self.run_cli()[0], 0)
        path = next(path for path in (self.output / 'receipts').glob('*.json')
                    if json.loads(path.read_text(encoding='utf-8')).get('status') == 'verified')
        receipt = json.loads(path.read_text(encoding='utf-8'))
        path.write_text(json.dumps({**receipt, 'sources': []}), encoding='utf-8')
        self.calls.clear()
        code, report = self.run_cli('read')
        self.assertEqual(code, 1)
        self.assertEqual(report['unresolved'][0]['reason'], 'receipt_source_mismatch')
        self.assertEqual(self.run_cli()[0], 0)
        self.assertEqual(self.calls, [])
        self.assertEqual(json.loads(path.read_text(encoding='utf-8')), receipt)
        del receipt['status']
        path.write_text(json.dumps(receipt), encoding='utf-8')
        self.assertEqual(self.run_cli('read')[0], 1)

    def test_read_rejects_manifest_with_lost_references(self):
        self.assertEqual(self.run_cli()[0], 0)
        path = self.output / 'manifest.json'
        manifest = json.loads(path.read_text(encoding='utf-8'))
        manifest['references'].pop()
        path.write_text(json.dumps(manifest), encoding='utf-8')
        with redirect_stderr(StringIO()) as error:
            status = catalog_acceptance.main(['read', str(self.output)])
        self.assertEqual(status, 2)
        self.assertIn('SHA-256', error.getvalue())

    def test_partial_catalog_and_unresolved_fields_prevent_acceptance(self):
        class PartialSite(ExampleSite):
            async def read_page(self, query):
                page = await super().read_page(query)
                if query.entry == self.sale:
                    row, = page.rows
                    fields = row.attachments + (Attachment('invalid', '0', 'other', 'invalid', 'bad'),
                                                Attachment('missing', '0', 'rate_table', 'missing'))
                    page = replace(page, rows=(replace(row, attachments=fields),))
                else:
                    page = replace(page, failures=(CatalogFailure('invalid_row', 'bad source row'),))
                return page

        code, report = self.run_cli(site=PartialSite)
        self.assertEqual(code, 1)
        self.assertFalse(report['catalogComplete'])
        self.assertEqual(report['counts'], {'verified': 4, 'empty': 1, 'unresolved': 2})
        self.assertEqual({r['reason'] for r in self.receipts() if r['status'] == 'unresolved'},
                         {'invalid', 'missing'})
        self.assertEqual(self.run_cli('read')[0], 1)
        self.calls.clear()
        self.assertEqual(self.run_cli(site=PartialSite)[0], 1)
        self.assertEqual(self.calls, ['/catalog', '/history'])

    def test_readable_pdf_and_material_limit_apply_to_shared_url(self):
        class LimitSite(ExampleSite):
            async def read_page(self, query):
                a = Attachment('cash', '0', 'cash_value_table', 'available', url='https://example.test/cash.pdf')
                b = replace(a, field='terms', kind='clause')
                c = self.attachment('broken', '0', '/broken.pdf')
                rate = replace(a, field='rate', kind='rate_table')
                return CatalogPage(self.sale_source, (CatalogRow(self.parent, '产品', self.sale_source, (b, a, c, rate)),))

        self.responses['/cash.pdf'] = pdf(72, 21 * 1024 * 1024)
        self.responses['/broken.pdf'] = b'%PDF-1.7 fake'
        code, _ = self.run_cli(site=LimitSite)
        self.assertEqual(code, 1)
        self.assertCountEqual(self.calls, ['/cash.pdf', '/broken.pdf'])
        reasons = {r['reference']['field']: r.get('reason') for r in self.receipts()}
        self.assertEqual(reasons, {'cash': None, 'rate': None, 'terms': 'too_large', 'broken': 'unreadable_pdf'})
        _, offline_report = self.run_cli('read')
        self.assertEqual(offline_report['countsByKind']['rate_table']['verified'], 1)

    def test_zip_members_are_saved_as_pdfs_and_can_be_repaired(self):
        archive = BytesIO()
        with ZipFile(archive, 'w', ZIP_DEFLATED) as bundle:
            bundle.writestr('历史版本/', b'')
            bundle.writestr('历史版本/条款.pdf', pdf(72))
            bundle.writestr('历史版本/说明书.pdf', pdf(80))
        self.responses['/primary.pdf'] = archive.getvalue()
        self.assertEqual(self.run_cli()[0], 0)
        receipt = next(item for item in self.receipts() if item.get('original', {}).get('format') == 'zip_members')
        original = receipt['original']
        self.assertEqual(original['sha256'], sha256(archive.getvalue()).hexdigest())
        self.assertNotIn('path', original)
        self.assertTrue(all(file.suffix == '.pdf' for file in (self.output / 'originals').iterdir()))
        self.assertEqual([member['entryIndex'] for member in original['members']], [1, 2])
        broken = self.output / original['members'][1]['path']
        broken.write_bytes(b'corrupt')
        self.assertEqual(self.run_cli('read')[0], 1)
        self.calls.clear()
        self.assertEqual(self.run_cli()[0], 0)
        self.assertEqual(self.calls, ['/primary.pdf'])
        self.assertEqual(broken.read_bytes(), pdf(80))

    def test_unsafe_zip_paths_report_incomplete_without_saving_the_archive(self):
        archive = BytesIO()
        with ZipFile(archive, 'w', ZIP_DEFLATED) as bundle:
            bundle.writestr('../outside.pdf', pdf(72))
        self.responses['/primary.pdf'] = archive.getvalue()
        self.assertEqual(self.run_cli()[0], 1)
        failed = next(item for item in self.receipts() if item.get('reason') == 'archive_incomplete')
        self.assertEqual(failed['archiveIssues'], [{'reason': 'unsafe_archive_paths'}])
        self.assertEqual(failed['archive']['sha256'], sha256(archive.getvalue()).hexdigest())
        self.assertNotIn('path', failed['archive'])
        self.assertEqual(list((self.output / 'originals').glob('*.zip')), [])


if __name__ == '__main__':
    unittest.main()
