
import hashlib
import json
import os
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from pypdf import PdfReader, PdfWriter

from baoxian_api import formula_workflow
from baoxian_api.agent_runtime import formula_extraction
from baoxian_api.documents import DocumentService
from baoxian_api.formula_inputs import FormulaInputService
from baoxian_api.product_formulas import MySQLProductFormulaRepository
from test_company_api import test_database_url
from test_numeric_pdf_layout import pdf_with_content
from test_saved_layouts import MemoryStorage


RULE = 'The death benefit equals twice the base sum assured.'


class FormulaWorkflowFixture(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.url = test_database_url()
        self.repository = MySQLProductFormulaRepository(self.url)
        self.storage = MemoryStorage()
        self.inputs = FormulaInputService(DocumentService(self.url, self.url, self.storage))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {'HERMES_HOME': str(self.root / 'hermes')}))
        self.termsno = 'f4-' + uuid4().hex
        self.peer_termsno = self.termsno + '-peer'
        self.company = self.repository.database.create({'name': self.termsno})['id']
        self.products = []
        self.addCleanup(self.clean)
        self.product, self.document = self.insert_product(self.termsno, 'AIA-021')
        self.peer, self.peer_document = self.insert_product(self.peer_termsno, 'AIA-094')

    def insert_product(self, termsno, filing):
        with self.repository.database._connect() as connection, connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO product (company_id,name,normalized_name,sales_status,status_fetched_at,
                                     source_url,category_code,category_name,association_record_id,filing_number)
                VALUES (%s,'Same name','Same name','on_sale',UTC_TIMESTAMP(),'fixture','life','Life',%s,%s)
                """, (self.company, termsno, filing))
            product = cursor.lastrowid
            self.products.append(product)
            cursor.execute("""
                INSERT INTO product_index_record (product_id,company_id,source_key,association_record_id,name,
                      normalized_name,sales_status,status_fetched_at,source_url,category_code,category_name,filing_number)
                VALUES (%s,%s,%s,%s,'Same name','Same name','on_sale',UTC_TIMESTAMP(),'fixture','life','Life',%s)
                """, (product, self.company, 'association:' + termsno, termsno, filing))
        return product, self.insert_document(product, 'clause')

    def insert_document(self, product, kind):
        body = pdf_with_content(f'BT /F1 10 Tf 18 100 Td ({RULE}) Tj ET'.encode())
        digest = hashlib.sha256(body).hexdigest()
        key = f'documents/{product}-{kind}.pdf'
        self.storage.objects[key] = body
        with self.repository.database._connect() as connection, connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO document (product_id,type,sha256,mime_type,size,storage_key)
                VALUES (%s,%s,%s,'application/pdf',%s,%s)
                """, (product, kind, digest, len(body), key))
            return cursor.lastrowid

    def clean(self):
        with self.repository.database._connect() as connection, connection.cursor() as cursor:
            for table in ('product_formula', 'document', 'product_index_record', 'product'):
                field = 'id' if table == 'product' else 'product_id'
                cursor.execute(f'DELETE FROM {table} WHERE {field} IN %s', (tuple(self.products),))
            cursor.execute('DELETE FROM company WHERE id=%s', (self.company,))

    def submission(self, block_id, *, title='Death benefit'):
        return {'formulas': [{
            'document_id': self.document, 'topic': 'Death', 'title': title, 'source_text': RULE,
            'definition': {'version': 1, 'result': 'death benefit', 'unit': 'currency',
                           'expression': '2 * base_sum_assured', 'branches': []},
            'source_position': {'page': 1, 'location': {'start': 0, 'end': len(RULE)},
                                'result_location': {'start': 4, 'end': 17}},
            'review_status': 'supported',
            'evidence': [{'document_id': self.document, 'page': 1, 'reference': {'block_id': block_id},
                          'quote': RULE, 'role': 'primary', 'layout_key': 'untrusted-model-key'}],
        }], 'coverage': [{'topic': 'Death', 'status': 'terms_covered'}],
            'complete_document_ids': [self.document]}


class FormulaBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_exhausted_budgets_preserve_progress_and_do_not_save_staged_draft(self):
        source = {'document_id': 6, 'type': 'cash_value_table', 'source_sha256': 'a' * 64,
                  'layout_schema': 'mapping-input-v1', 'layout_sha256': 'b' * 64,
                  'coverage': {'expected_pages': 2, 'readable_pages': [1, 2], 'status': 'complete'},
                  'layout': {'schema': 'mapping-input-v1', 'pages': [{'page': 1}, {'page': 2}]}}
        prepared = dict.fromkeys(formula_workflow._PRODUCT_FIELDS)
        prepared.update(product_id=42, documents=[source])
        inputs = SimpleNamespace(prepare=AsyncMock(return_value=prepared))
        repository = Mock()
        for reason in ('iteration_budget_exhausted', 'wall_clock_budget_exhausted'):
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as directory:
                now = [10.0]

                def turn(message, system, config, task_id, tools):
                    self.assertEqual(config['max_iterations'], 7)
                    self.assertEqual(config['run_budget_seconds'], 15)
                    self.assertEqual(config['model'], 'deepseek-flash')
                    self.assertIn('female age 20', message)
                    invoke = {tool['schema']['name']: tool['handler'] for tool in tools}
                    invoke['read_formula_layout']({'document_id': 6, 'page': 1})
                    self.assertEqual(invoke['submit_formula_draft']({'formulas': [], 'coverage': []})['status'],
                                     'accepted')
                    if reason == 'wall_clock_budget_exhausted':
                        now[0] += 16
                        self.assertEqual(invoke['read_formula_layout']({'document_id': 6, 'page': 2})['reason'],
                                         reason)
                    return {'status': 'completed', 'tool_calls': [],
                            'turn': {'turn_exit_reason': 'max_iterations_reached(7)'}}

                with (patch.dict(os.environ, {'HERMES_HOME': directory}),
                      patch.object(formula_extraction, 'monotonic', side_effect=lambda: now[0]),
                      patch.object(formula_extraction, 'run_external', side_effect=turn)):
                    receipt = await formula_workflow.extract_and_save(
                        inputs, repository, 'fixture', task_id='budget', output_dir=directory,
                        session_config={'model': 'deepseek-flash', 'max_iterations': 7, 'run_budget_seconds': 15},
                        task_goal='female age 20',
                    )
                self.assertEqual(receipt['failure']['reason'], reason)
                self.assertEqual(receipt['saved_formula_ids'], [])
                self.assertEqual(receipt['extraction']['cash_value_progress'][6]['pages_unread'], [2])
                path = Path(receipt['extraction']['progress_path'])
                events = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]
                self.assertEqual(events[1]['operation'], 'read_formula_layout')
                self.assertEqual(events[-1]['reason'], reason)
        repository.save.assert_not_called()


class FormulaWorkflowTests(FormulaWorkflowFixture):
    def scripted_turn(self, *, status='completed', load_skill=True, submit=True,
                      empty=False, title='Death benefit', second_page=None, before_return=None):
        def turn(message, system, config, task_id, tools):
            invoke = {tool['schema']['name']: tool['handler'] for tool in tools}
            invoke['list_formula_sources']({})
            target = {'document_id': self.document}
            invoke['read_formula_layout'](target)
            page = invoke['read_formula_layout']({**target, 'page': 1})
            self.assertEqual(page['status'], 'read', page)
            if second_page is not None:
                self.assertEqual(invoke['read_formula_layout']({**target, 'page': 2})['status'], second_page)
            self.assertEqual(invoke['read_formula_original']({**target, 'page': 1})['status'], 'read')
            if submit:
                draft = self.submission(page['blocks'][0]['block_id'], title=title)
                if empty:
                    draft['formulas'] = []
                self.assertEqual(invoke['submit_formula_draft'](draft)['status'], 'accepted')
            if before_return:
                before_return()
            skill = (formula_extraction.SKILL_PATH / 'SKILL.md').read_text(encoding='utf-8')
            return {'status': status, 'tool_calls': [{
                'name': 'skill_view', 'arguments': {'name': formula_extraction.SKILL_NAME},
                'result': {'success': load_skill, 'content': skill},
            }]}
        return turn

    async def run_workflow(self, script, **options):
        with patch.object(formula_extraction, 'run_external', side_effect=script):
            return await formula_workflow.extract_and_save(
                self.inputs, self.repository, self.termsno, task_id='f4-' + uuid4().hex,
                session_config={}, output_dir=self.root, **options,
            )

    async def test_index_to_sql_readback_and_identical_replay(self):
        first = await self.run_workflow(self.scripted_turn())
        self.assertEqual(first['status'], 'saved', first.get('failure'))
        self.assertEqual(first['product']['product_id'], self.product)
        self.assertEqual(first['product']['filing_number'], 'AIA-021')
        self.assertTrue(first['extraction']['skill']['loaded'])
        self.assertTrue(first['complete'])
        row, = first['formulas']
        citation, = row['evidence']
        self.assertNotEqual(citation['layout_key'], 'untrusted-model-key')
        layout_body = self.storage.objects[citation['layout_key']]
        self.assertEqual(citation['layout_sha256'], hashlib.sha256(layout_body).hexdigest())
        page, = row['evidence_pages']
        self.assertEqual(page['page']['page_number'], 1)
        self.assertIn(RULE, page['page']['raw_text'])
        self.assertEqual(row['definition']['expression'], '2 * base_sum_assured')
        self.assertEqual(self.repository.list_by_product(self.peer), [])
        second = await self.run_workflow(self.scripted_turn())
        self.assertEqual(second['saved_formula_ids'], [row['id']])
        self.assertEqual(second['formulas'], first['formulas'])

    async def test_cross_product_and_failure_receipts_preserve_rules(self):
        initial = await self.run_workflow(self.scripted_turn())
        self.assertEqual(initial['status'], 'saved')
        rejected = await self.run_workflow(self.scripted_turn(), document_ids=[self.peer_document])
        self.assertEqual(rejected['failure']['stage'], 'prepare')
        for options, reason in (
            ({'status': 'partial'}, 'external_not_completed'),
            ({'load_skill': False}, 'formula_skill_not_loaded'),
            ({'submit': False}, 'formula_draft_not_accepted'),
        ):
            with self.subTest(reason=reason):
                report = await self.run_workflow(self.scripted_turn(**options, empty=True))
                self.assertEqual(report['status'], 'failed')
                self.assertEqual(report['failure']['reason'], reason)
                self.assertEqual(report['saved_formula_ids'], [])
                self.assertEqual(len(self.repository.list_by_product(self.product)), 1)

    async def test_unread_sources_preserve_complete_rule(self):
        initial = await self.run_workflow(self.scripted_turn())
        self.assertEqual(initial['status'], 'saved')
        self.insert_document(self.product, 'prospectus')
        unread = await self.run_workflow(self.scripted_turn(title='Partial reading'))
        self.assertEqual(unread['status'], 'saved')
        self.assertFalse(unread['complete'])
        self.assertEqual(unread['formulas'][0]['title'], 'Death benefit')

    async def test_missing_page_preserves_full_rule_and_reports_empty_partial_read(self):
        prepared = await self.inputs.prepare(self.termsno)
        item, = prepared['documents']
        key = item['source_pdf_key']
        original = PdfReader(BytesIO(self.storage.objects[key])).pages[0]
        writer = PdfWriter()
        writer.add_page(original)
        writer.add_page(original)
        output = BytesIO()
        writer.write(output)
        self.storage.objects[key] = output.getvalue()
        digest = hashlib.sha256(output.getvalue()).hexdigest()
        with self.repository.database._connect() as connection, connection.cursor() as cursor:
            cursor.execute('UPDATE document SET sha256=%s WHERE id=%s', (digest, self.document))

        full = await self.run_workflow(self.scripted_turn(second_page='read'))
        self.assertTrue(full['complete'], full.get('failure'))
        saved_key = f'layouts/v1/{self.document}/clause/{digest}.json'
        layout = json.loads(self.storage.objects[saved_key])
        layout['pages'] = layout['pages'][:1]
        self.storage.objects[saved_key] = json.dumps(layout).encode()
        report = await self.run_workflow(self.scripted_turn(second_page='missing', empty=True))
        self.assertEqual(report['status'], 'no_formulas')
        self.assertFalse(report['complete'])
        self.assertEqual(report['formulas'], full['formulas'])
        self.assertEqual(report['extraction']['draft']['reading_scope'][self.document]['pages'], [1])
        self.assertEqual(report['extraction']['sources']['documents'][0]['coverage']['missing_pages'], [2])

    async def test_successful_empty_full_read_reconciles_exact_scope(self):
        initial = await self.run_workflow(self.scripted_turn())
        self.assertEqual(initial['status'], 'saved')
        empty = await self.run_workflow(self.scripted_turn(empty=True))
        self.assertEqual(empty['status'], 'no_formulas')
        self.assertTrue(empty['complete'])
        self.assertEqual(empty['formulas'], [])

    async def test_version_replaced_before_write_cannot_commit(self):
        initial = await self.run_workflow(self.scripted_turn())
        self.assertEqual(initial['status'], 'saved')

        def supersede():
            with self.repository.database._connect() as connection, connection.cursor() as cursor:
                cursor.execute("UPDATE document SET link_status='historical' WHERE id=%s", (self.document,))

        report = await self.run_workflow(self.scripted_turn(before_return=supersede, empty=True))
        self.assertEqual(report['status'], 'failed')
        self.assertEqual(report['failure']['stage'], 'save')
        self.assertEqual(self.repository.list_by_product(self.product), [])
        old, = self.repository.list_by_product(self.product, document_id=self.document)
        self.assertEqual(old['id'], initial['saved_formula_ids'][0])
