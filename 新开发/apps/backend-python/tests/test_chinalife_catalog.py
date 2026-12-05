import json
from pathlib import Path
import unittest
from urllib.parse import parse_qs, urlsplit

from baoxian_api.chinalife_adapter import ChinaLifeAdapter
from baoxian_api.official_catalog import CatalogQuery, CatalogReader
from baoxian_api.official_identity import resolve_catalog
from baoxian_api.product_catalog import ProductCatalog


FIXTURE = Path(__file__).parent / 'fixtures' / 'chinalife_catalog.json'


class FixtureGateway:
    def __init__(self):
        self.responses = json.loads(FIXTURE.read_text(encoding='utf-8'))
        self.requests = []

    async def fetch_page(self, url):
        path = urlsplit(url).path
        params = parse_qs(urlsplit(url).query, keep_blank_values=True)
        self.requests.append((path, params))
        if 'category' in params:
            key = 'category'
        elif 'riskInfo' in params:
            key = 'risk'
        elif 'productName' in params:
            key = 'history_next' if params['page'] == ['2'] else 'history'
        elif params['type'] == ['2']:
            key = 'stopped'
        else:
            key = 'sale_next' if params['page'] == ['2'] else 'sale'
        return {'url': url, 'html': json.dumps(self.responses[key], ensure_ascii=False)}


class ChinaLifeCatalogTest(unittest.IsolatedAsyncioTestCase):
    async def test_failed_history_only_blocks_the_proven_identity_scope(self):
        name = '当前保险'
        for parent_name, parent_clause, product_filing, expected in (
            ('其他保险', 'B', 'A', 'exact_filing_match'),
            (name, 'B', 'A', 'incomplete_catalog'),
            ('其他保险', 'A', 'A', 'incomplete_catalog'),
            ('其他保险', None, 'A', 'incomplete_catalog'),
            ('其他保险', 'B', None, 'incomplete_catalog'),
        ):
            with self.subTest(parent=parent_name, parent_clause=parent_clause, product_filing=product_filing):
                gateway = FixtureGateway()
                target = {'productname': name, 'id': 'target', 'clause': '/upload/A.pdf'}
                parent = {'productname': parent_name, 'id': 'outside-history', 'historyflag': 'Y'}
                if parent_clause:
                    parent['clause'] = f'/upload/{parent_clause}.pdf'
                gateway.responses.update(sale={'count': 2, 'list': [target, parent]},
                                         stopped={'count': 0, 'list': []}, history={'unavailable': True})
                product = {'id': 1, 'name': name}
                if product_filing:
                    product['filingEvidence'] = [{'filing': {'status': 'verified', 'normalized': product_filing}}]

                async def read_filing(url):
                    code = url.rsplit('/', 1)[-1].removesuffix('.pdf')
                    return {'status': 'homepage_only', 'normalized': code, 'homepage': {'sha256': code * 64}}

                catalog = await CatalogReader(ChinaLifeAdapter(gateway)).walk()
                report = await resolve_catalog(catalog, [product], read_filing)
                self.assertFalse(report['coverageComplete'])
                self.assertEqual(report['notFoundProductIds'], [])
                failure, = report['pageFailures']
                self.assertEqual(failure['parentRef']['row_key'], 'outside-history')
                self.assertEqual(failure['productIds'], [] if expected == 'exact_filing_match' else [1])
                candidate = next(row for row in report['candidates'] if row['downloadUrl'].endswith('/A.pdf'))
                self.assertEqual(candidate['matchEvidence']['reason'], expected)
                self.assertEqual(candidate['matchStatus'], 'matched' if expected == 'exact_filing_match' else 'ambiguous')

    async def test_reads_site_rows_and_linked_catalogs(self):
        gateway = FixtureGateway()
        result = await CatalogReader(ChinaLifeAdapter(gateway)).walk(page_size=1)
        self.assertTrue(result.complete, result.failures)
        sale, newer, stopped, old, older, category, risk = result.rows
        self.assertEqual([item.observed_rows for item in result.coverage], [2, 1, 2, 1, 1])
        self.assertEqual(sale.name, stopped.name)
        self.assertNotEqual(sale.ref, stopped.ref)
        self.assertEqual([sale.ref.row_key, newer.ref.row_key, stopped.ref.row_key], ['sale-1', 'sale-2', 'stop-1'])
        self.assertEqual([sale.version_status, stopped.version_status, old.version_status],
                         ['current', 'current', 'historical'])
        for child in (old, older, category, risk):
            self.assertEqual(child.parent, sale.ref)
        self.assertEqual([old.ref.version_key, older.ref.version_key], ['history-1', 'history-2'])
        self.assertEqual(old.version_evidence['stop_sell_time'], '2026年03月01日')
        self.assertEqual(category.version_evidence['c_category'], '历史分类')
        self.assertEqual(risk.version_evidence['c_risk_level'], 'R2')
        self.assertIn('history-1', old.source.snapshot)
        self.assertEqual(gateway.requests[3][1], {
            'page': ['1'], 'pageSize': ['1'], 'productName': [sale.name],
            'remark': [''], 'id': ['sale-1'],
        })
        self.assertEqual(gateway.requests[5][1], {'category': ['sale-1']})
        self.assertEqual(gateway.requests[6][1], {'riskInfo': ['sale-1']})
        self.assertIn('/json/plugin/', gateway.requests[5][0])
        self.assertIn('/json/app/product_info_publish/plugin/', gateway.requests[3][0])
        sale_fields = {attachment.field: attachment for attachment in sale.attachments}
        self.assertEqual([sale_fields[field].status for field in
                          ('clause', 'ratestable', 'cashvalue', 'productdescription', 'othermessage')],
                         ['available', 'empty', 'empty', 'invalid', 'available'])
        self.assertEqual(sale_fields['clause'].url, 'https://www.e-chinalife.com/upload/current.pdf')
        self.assertEqual(sale_fields['othermessage'].source_category, '其他材料')
        self.assertNotIn('stopsellmessage', sale_fields)
        self.assertEqual({item.field: item.status for item in stopped.attachments}['clause'], 'missing')
        notice = next(item for item in stopped.attachments if item.field == 'stopsellmessage')
        self.assertEqual((notice.status, notice.source_category), ('available', '停售相关信息'))

    async def test_retains_good_rows_when_association_fields_are_absent(self):
        gateway = FixtureGateway()
        gateway.responses['sale']['list'].append({'productname': '无官网 ID'})
        adapter = ChinaLifeAdapter(gateway)
        page = await adapter.read_page(CatalogQuery(adapter.list_catalogs()[0], page_size=2))
        self.assertEqual([row.ref.row_key for row in page.rows], ['sale-1'])
        self.assertEqual(page.observed_count, 2)
        self.assertEqual([failure.code for failure in page.failures], ['invalid_row'])
        self.assertEqual(len(page.child_queries), 3)

    async def test_walk_reports_pagination_and_child_failures(self):
        gateway = FixtureGateway()
        gateway.responses['sale_next']['count'] = '3'
        gateway.responses['risk'] = {'unexpected': []}
        result = await CatalogReader(ChinaLifeAdapter(gateway)).walk(page_size=1)
        self.assertFalse(result.complete)
        self.assertIn('pagination_mismatch', {failure.code for failure in result.failures})
        risk_failure = next(failure for failure in result.failures if failure.entry_key == 'risk')
        self.assertEqual(risk_failure.parent, result.rows[0].ref)
        self.assertEqual(risk_failure.code, 'invalid_response')

    async def test_replays_observed_history_row(self):
        gateway = FixtureGateway()
        # Selected fields from the 2026-12-02 history response for this parent ID.
        parent = gateway.responses['sale']['list'][0]
        parent.update(id='3b9b9133-e91f-4c14-a2d1-e4e248a01b9a',
                      productname='国寿鸿泽人生年金保险（分红型）', historyflag='Y')
        gateway.responses['history'] = gateway.responses['observed_history']
        reader = CatalogReader(ChinaLifeAdapter(gateway))
        root = await reader.read_page(CatalogQuery(reader.adapter.list_catalogs()[0]))
        history = root.child_queries[0]
        page = await reader.read_page(CatalogQuery(history.entry, parent=history.parent))
        row, = page.rows
        self.assertEqual(row.ref.row_key, '0e5a18ac-7ed2-409b-aed4-da8ba9b8e167')
        self.assertEqual(row.parent.row_key, '3b9b9133-e91f-4c14-a2d1-e4e248a01b9a')
        self.assertIsNone(row.version_evidence['stop_sell_time'])
        self.assertEqual([item.status for item in row.attachments], ['available', 'empty', 'empty'])
        self.assertEqual(row.attachments[0].raw, json.loads(page.source.snapshot)['list'][0]['clause'])

    async def test_public_query_lists_disclosed_materials_and_field_statuses(self):
        gateway = FixtureGateway()
        product = {'id': 1, 'name': gateway.responses['sale']['list'][0]['productname']}
        catalog = ProductCatalog(ChinaLifeAdapter(gateway), {'id': 1}, [product])
        receipt = await catalog.query('在售', 0, 1, '', {1})
        statuses = {item['attachmentRef']['field']: item['status'] for item in receipt['materials']}
        self.assertEqual(statuses, {
            'clause': 'available', 'productdescription': 'invalid', 'ratestable': 'empty',
            'cashvalue': 'empty', 'othermessage': 'available',
        })
        following = await catalog.query('在售', 1, 1, '', {1})
        self.assertEqual(next(item['status'] for item in following['materials']
                              if item['attachmentRef']['field'] == 'cashvalue'), 'missing')

    async def test_public_history_query_preserves_observed_standard_table_and_parent_scope(self):
        gateway = FixtureGateway()
        history = gateway.responses['observed_standard_table']['list'][0]
        parent = gateway.responses['stopped']['list'][0]
        parent.update(id='bb9511dd-3917-4472-8a27-619391a3eea8', productname=history['productname'], historyflag='Y')
        gateway.responses['history'] = gateway.responses['observed_standard_table']
        products = [{'id': 1, 'name': parent['productname']}, {'id': 2, 'name': '其他产品'}]
        catalog = ProductCatalog(ChinaLifeAdapter(gateway), {'id': 1}, products)
        receipt = await catalog.query('停售', 0, 15, '', {1, 2})
        child, = receipt['childCatalogs']
        result = await catalog.query('停售', 0, 15, '', {1, 2}, child['catalogRef'])

        self.assertEqual(result['status'], 'complete')
        self.assertEqual(result['queryScope']['productIds'], [1])
        self.assertEqual(result['matchedProductIds'], [1])
        self.assertEqual(result['notFoundProductIds'], [])
        self.assertEqual(result['unsearchedProductIds'], [2])
        self.assertEqual([item['type'] for item in result['candidates']], ['clause', 'prospectus'])
        self.assertEqual([item['type'] for item in result['materials']], ['clause', 'prospectus', 'other_material'])
        table = result['materials'][-1]
        self.assertEqual((table['status'], table['versionStatus'], table['sourceCategory']),
                         ('available', 'historical', '其他材料'))
        self.assertEqual(table['downloadUrl'], 'https://www.e-chinalife.com' + history['othermessage'])
        self.assertEqual(table['sourcePageUrl'], result['sourcePageUrl'])
        self.assertEqual(table['sourceRef']['parentRef'], child['parentRef'])
        self.assertEqual(table['attachmentRef']['row']['row_key'], history['id'])
