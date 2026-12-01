from hashlib import sha256
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from baoxian_api.agent_runtime import formula_extraction


def document(number, kind, layout, *, expected=1):
    layout = {'source_sha256': 'a' * 64, **layout}
    return {'document_id': number, 'type': kind, 'source_sha256': 'a' * 64,
            'layout_schema': layout['schema'], 'layout_sha256': 'b' * 64, 'layout': layout,
            'coverage': {'status': 'partial' if expected > 1 else 'complete', 'expected_pages': expected,
                         'readable_pages': [1], 'missing_pages': list(range(2, expected + 1)),
                         'unreadable_pages': []}}


def text_document(number, kind, text, **kwargs):
    return document(number, kind, {
        'schema': 'document-content-v1', 'pages': [{'page_number': 1}],
        'blocks': [{'page_number': 1, 'block_id': f'block-{number}', 'raw_text': text}],
    }, **kwargs)


class FormulaExtractionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict('os.environ', {'HERMES_HOME': home}))

    async def run_task(self, documents, script, **options):
        with patch.object(formula_extraction, 'run_hermes') as host:
            def turn(message, system, config, task_id, tools):
                result = script(message, {tool['schema']['name']: tool['handler'] for tool in tools})
                return {'status': 'completed', 'tool_calls': result or []}
            host.side_effect = turn
            return await formula_extraction.run_formula_extraction(
                {'product_id': 20, 'termsno': 'test-termsno', 'documents': documents},
                task_id='f3-test', provider_config={}, **options,
            )

    async def test_scoped_layout_evidence_and_template_external_expression(self):
        clause = '额外给付等于阶梯函数乘累计追加保险费。'
        def script(message, invoke):
            self.assertIn('skill_view', message)
            self.assertNotIn('normalize_formula_table', invoke)
            self.assertNotIn('validate_cash_value_fit', invoke)
            self.assertEqual(invoke['list_formula_sources']({})['documents'][0]['document_id'], 3)
            self.assertEqual(invoke['read_formula_layout']({'document_id': 99, 'page': 1})['status'], 'failed')
            self.assertEqual(invoke['read_formula_layout']({'document_id': 3, 'page': 2})['status'], 'missing')
            evidence = {'document_id': '3', 'page': 1, 'reference': {'block_id': 'block-3'},
                        'quote': clause, 'role': 'primary'}
            formula = {'document_id': '3', 'topic': '追加责任', 'title': '阶梯给付', 'source_text': clause,
                       'definition': {'version': 1, 'expression': 'step(t) × sum(additional_premiums)', 'unit': '元'},
                       'review_status': 'supported', 'evidence': [evidence],
                       'source_position': {'page': 1, 'location': {'bbox': [0, 1, 3, 4]},
                                           'result_location': {'text': '额外给付'}}}
            submission = {'formulas': [formula], 'complete_document_ids': ['3'], 'coverage': []}
            self.assertEqual(invoke['submit_formula_draft'](submission)['status'], 'failed')
            reply = invoke['read_formula_layout']({'document_id': '3', 'page': 1})
            self.assertEqual(reply['status'], 'read')
            self.assertEqual(reply['document_id'], 3)
            self.assertEqual(invoke['read_formula_layout']({'document_id': '99', 'page': 1})['status'], 'failed')
            self.assertEqual(invoke['submit_formula_draft'](submission)['status'], 'accepted')

        result = await self.run_task([text_document(3, 'terms', clause, expected=2)], script)
        self.assertEqual(result['draft']['formulas'][0]['definition']['expression'],
                         'step(t) × sum(additional_premiums)')
        self.assertEqual(result['draft']['reading_scope'][3]['pages'], [1])
        self.assertFalse(result['draft']['reading_scope'][3]['complete'])
        self.assertEqual(result['draft']['formulas'][0]['document_id'], 3)
        self.assertEqual(result['draft']['formulas'][0]['evidence'][0]['document_id'], 3)
        self.assertEqual(result['draft']['formulas'][0]['evidence'][0]['layout_sha256'], 'b' * 64)

    async def test_records_rule_level_coverage_and_protects_unread_support_document(self):
        def script(message, invoke):
            self.assertIn('compare_brochure', message)
            for number in (3, 4):
                invoke['read_formula_layout']({'document_id': number, 'page': 1})
            coverage = [{'topic': '身故保险金', 'status': 'terms_covered',
                         'references': [{'document_id': number, 'page': 1,
                                         'reference': {'block_id': f'block-{number}'}} for number in (3, 4)]},
                        {'topic': '利益演示', 'status': 'supplemental', 'kind': 'illustration',
                         'references': [{'document_id': 4, 'page': 1, 'reference': {'block_id': 'block-4'}}]}]
            self.assertEqual(invoke['submit_formula_draft']({
                'formulas': [], 'complete_document_ids': [3], 'coverage': coverage,
            })['status'], 'accepted')
        result = await self.run_task([text_document(3, 'terms', '给付为基本保额。'),
                                      text_document(4, 'product_description', '演示按年末金额。')],
                                     script, compare_brochure=True)
        self.assertTrue(result['draft']['reading_scope'][3]['complete'])
        self.assertFalse(result['draft']['reading_scope'][4]['complete'])
        self.assertEqual([row['status'] for row in result['draft']['coverage']], ['terms_covered', 'supplemental'])
        self.assertEqual(result['draft']['formulas'], [])

    async def test_cash_value_fit_checks_held_out_original_cell(self):
        cash = document(6, 'cash_value_table', {
            'schema': 'mapping-input-v1', 'pages': [{'page': 1}],
            'contexts': [], 'tables': [{'table_id': 'cash-1', 'page': 1, 'column_count': 2,
                        'grid': [[['1', 1, 1], ['20', 1, 1]], [['2', 1, 1], ['31', 1, 1]],
                                 [['3', 1, 1], ['40', 1, 1]]]}],
        })
        def script(message, invoke):
            invoke['read_formula_layout']({'document_id': 6, 'page': 1})
            normalized = invoke['normalize_formula_table']({
                'document_id': 6, 'segments': [{
                    'id': 'cash', 'conditions': {'sex': 'F'},
                    'measure': {'quantity': 'cash_value', 'denominator': 'sum_assured',
                                'unit': '元', 'basis': '1000'},
                    'regions': [{'table_id': 'cash-1', 'mode': 'enumerated', 'columns': [1, 2],
                                 'row_axes': {'year': {'column': 0, 'integer': True}}}],
                }],
            })
            self.assertEqual(normalized['status'], 'complete', normalized)
            validate = invoke['validate_cash_value_fit']
            fit_args = {
                'normalization_id': normalized['normalization_id'], 'segment': 'cash', 'axis': 'year',
                'conditions': {'sex': 'F'}, 'holdout': [2], 'absolute_tolerance': '0.5',
            }
            fit = validate(fit_args)
            self.assertEqual(fit['status'], 'outside_tolerance', fit)
            self.assertEqual(fit['checks'][0]['actual'], '31')
            self.assertEqual(fit['checks'][0]['predicted'], '30')
            self.assertEqual(fit['checks'][0]['source']['row'], 1)
            self.assertEqual(fit['measure']['basis'], '1000')
            self.assertEqual(validate({**fit_args, 'absolute_tolerance': '1'})['status'], 'within_tolerance')

        await self.run_task([cash], script)

    async def test_partial_table_read_does_not_support_full_table_evidence_or_complete_scope(self):
        cash = document(6, 'cash_value_table', {
            'schema': 'mapping-input-v1', 'pages': [{'page': 1}],
            'tables': [{'table_id': 'cash', 'page': 1, 'column_count': 2,
                        'grid': [[['1', 1, 1], ['23', 1, 1]], [['2', 1, 1], ['47', 1, 1]]]}],
        })

        def script(message, invoke):
            read = {'document_id': 6, 'page': 1}
            submit = invoke['submit_formula_draft']

            def cite(reference):
                return submit({'formulas': [], 'complete_document_ids': [6], 'coverage': [
                    {'topic': '现金价值', 'references': [{**read, 'reference': {'table_id': 'cash', **reference}}]},
                ]})

            unread = cite({'row': 0, 'column': 1})
            self.assertEqual(unread['reason'], 'complete_document_not_read')
            self.assertEqual(unread['document_ids'], [6])
            invoke['read_formula_layout'](read)
            invoke['read_formula_layout']({**read, 'table_id': 'cash', 'rows': [0, 1]})

            malformed = submit({'formulas': [], 'coverage': [
                {'references': [{**read, 'reference': '{table_id,row,column}'}]},
            ]})
            self.assertEqual(malformed['reason'], 'evidence_reference_not_read')
            self.assertIn('JSON object', malformed['hint'])
            self.assertEqual(cite({})['status'], 'failed')
            self.assertEqual(cite({'rows': [0, 1, 2]})['status'], 'failed')
            unread = cite({'row': 1, 'column': 1})
            self.assertEqual(unread['reason'], 'evidence_reference_not_read')
            self.assertEqual(unread['next_read'], {**read, 'table_id': 'cash', 'rows': [1, 2], 'columns': [1, 2]})
            result = cite({'row': 0, 'column': 1})
            self.assertEqual(result['status'], 'accepted')
            self.assertFalse(result['reading_scope'][6]['complete'])

            invoke['read_formula_layout']({**read, 'table_id': 'cash'})
            result = cite({})
            self.assertEqual(result['status'], 'accepted')
            self.assertTrue(result['reading_scope'][6]['complete'])

        await self.run_task([cash], script)

    async def test_reads_verified_pdf_page_to_png(self):
        body = (Path(__file__).with_name('fixtures') / 'numeric_agent_eval' / 'continuation.pdf').read_bytes()
        key = 'documents/source.pdf'

        class RetainedDocuments:
            storage = SimpleNamespace(exists=lambda requested: requested == key)

            async def _storage_call(self, call, *args):
                return call(*args)

            async def _read_saved_layout(self, requested):
                return body

        terms = {**text_document(3, 'clause', 'for original read'),
                 'source_pdf_key': key, 'source_sha256': sha256(body).hexdigest()}
        output_dir = self.enterContext(tempfile.TemporaryDirectory())

        def script(message, invoke):
            original = invoke['read_formula_original']({'document_id': 3, 'page': 1})
            self.assertEqual(original['status'], 'read', original)
            self.assertTrue(original['native_text'])
            self.assertEqual(Path(original['image_path']).read_bytes()[:8], b'\x89PNG\r\n\x1a\n')

        await self.run_task([terms], script, output_dir=output_dir,
                            input_service=SimpleNamespace(documents=RetainedDocuments()))
