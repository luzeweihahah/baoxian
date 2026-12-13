from hashlib import sha256
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import create_autospec, patch

from baoxian_api.agent_runtime import formula_extraction
from baoxian_api.documents import DocumentService
from baoxian_api.storage import MinioStorage
from numeric_fixtures import rate_result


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

    async def run_task(self, documents, script, *, session_config=None, **options):
        with patch.object(formula_extraction, 'run_external') as host:
            def turn(message, system, config, task_id, tools):
                result = script(message, {tool['schema']['name']: tool['handler'] for tool in tools})
                return {'status': 'completed', 'tool_calls': result or []}
            host.side_effect = turn
            return await formula_extraction.run_formula_extraction(
                {'product_id': 20, 'termsno': 'test-termsno', 'documents': documents},
                task_id='f3-test', session_config=session_config or {}, **options,
            )

    async def test_receipt_uses_the_skill_text_staged_before_the_turn(self):
        source = Path(self.enterContext(tempfile.TemporaryDirectory()))
        skill = source / 'SKILL.md'
        skill.write_text('Original instructions', encoding='utf-8')

        def script(message, invoke):
            skill.write_text('Updated instructions', encoding='utf-8')
            return [{'name': 'skill_view', 'arguments': {'name': formula_extraction.SKILL_NAME},
                     'result': {'success': True, 'content': 'Original instructions'}}]

        with patch.object(formula_extraction, 'SKILL_PATH', source):
            result = await self.run_task([], script)
        self.assertTrue(result['skill']['loaded'])

    def test_named_reviewed_result_requires_a_dependency_inventory_for_missing_inputs(self):
        task = formula_extraction._FormulaTask(
            {'product_id': 20, 'documents': [text_document(3, 'clause', '见同日金额')]}, None, None, 'missing',
        )
        task.read_formula_layout(3, page=1)
        formula = {'document_id': 3, 'topic': '给付', 'title': '给付', 'source_text': '见同日金额',
                   'review_status': 'needs_review',
                   'evidence': [{'document_id': 3, 'page': 1, 'reference': {'block_id': 'block-3'},
                                 'quote': '见同日金额', 'role': 'primary'}],
                   'source_position': {'page': 1, 'location': {'text': '见'}, 'result_location': {'text': '金额'}},
                   'definition': {'version': 1, 'result_key': 'benefit', 'dependencies': [],
                                  'unresolved': ['待取得当日金额']}}
        with self.assertRaisesRegex(ValueError, 'missing_inputs_inventory_required'):
            task.submit_formula_draft([formula], [])
        formula['definition']['missing_inputs'] = [{'name': '当日金额'}]
        with self.assertRaisesRegex(ValueError, 'missing_input_requires_name_and_branch'):
            task.submit_formula_draft([formula], [])
        formula['definition']['dependencies'] = [{'name': '当日金额', 'kind': 'missing'}]
        formula['definition']['missing_inputs'] = [{'name': '当日金额', 'branch': '年度内'}]
        task.submit_formula_draft([formula], [])
        self.assertEqual(task.draft['formulas'][0]['definition']['dependencies'],
                         [{'kind': 'missing', 'name': '当日金额', 'branch': '年度内'}])

    def test_rate_table_is_read_only_and_requires_a_published_artifact(self):
        clause = text_document(3, 'clause', '年龄误报时按实付和应付保费的比例给付。')
        rate = document(6, 'rate_table', {'schema': 'mapping-input-v1', 'pages': [{'page': 1}],
                                         'tables': [{'table_id': 'rate', 'page': 1, 'column_count': 1,
                                                     'grid': [[['9.76', 1, 1]], [['10.50', 1, 1]]]}]})
        prepared = {'product_id': 20, 'documents': [clause, rate]}
        task = formula_extraction._FormulaTask(prepared, None, None, 'rate-table')
        with self.assertRaisesRegex(ValueError, 'published_rate_table_required'):
            task.read_formula_layout(6, page=1)
        self.assertNotIn('normalize_formula_table', {tool['schema']['name'] for tool in task.tools()})

        source = {'document_id': 6, 'source_sha256': 'a' * 64, 'layout_version': 'mapping-input-v1',
                  'layout_sha256': 'b' * 64, 'layout_revision_id': 'c' * 64, 'payload_sha256': 'd' * 64}
        native = rate_result([({'age': 30, 'sex': 'male'}, '9.76'),
                              ({'age': 31, 'sex': 'male'}, '10.50')])
        native['segments'][0]['id'] = 'rate'
        native['segments'][1]['id'] = 'other-rate'
        cell = {'page': 1, 'table_id': 'rate', 'row': 0, 'column': 0}
        prepared['published_numeric'] = {
            21: {'source': source, 'result': native},
        }
        task = formula_extraction._FormulaTask(prepared, None, None, 'published-rate-table')
        published = task.read_published_numeric_table(21, 'rate')
        self.assertEqual(published['observations'][0]['value'], '9.76')
        self.assertEqual(published['observations'][0]['source'], cell)
        self.assertEqual(published['observations'][0]['conditions'], {'age': 30, 'sex': 'male'})
        with self.assertRaisesRegex(ValueError, 'rate_table_requires_published_read'):
            task.read_formula_layout(6, page=1)
        with self.assertRaisesRegex(ValueError, 'rate_table_requires_published_read'):
            task.read_formula_original(6, page=1)
        with self.assertRaisesRegex(ValueError, 'use_published_numeric_table'):
            task.normalize_formula_table(6, [])
        with self.assertRaisesRegex(ValueError, 'rate_table_formula_outside_scope'):
            task.submit_formula_draft([{'document_id': 6, 'evidence': []}], [])
        with self.assertRaisesRegex(ValueError, 'evidence_reference_not_read'):
            task._reference({'document_id': 6, 'page': 1, 'reference': {**cell, 'row': 1}})
        task.read_formula_layout(3, page=1)
        evidence = [{'document_id': 3, 'page': 1, 'reference': {'block_id': 'block-3'},
                     'quote': '按实付和应付保费的比例给付', 'role': 'primary'},
                    {'document_id': 6, 'page': 1, 'reference': cell, 'quote': '9.76', 'role': 'support'}]
        formula = {'document_id': 3, 'topic': '给付调整', 'title': '年龄误告给付',
                   'source_text': evidence[0]['quote'], 'evidence': evidence, 'review_status': 'supported',
                   'source_position': {'page': 1, 'location': {'bbox': [0, 1, 3, 4]},
                                       'result_location': {'text': '给付'}},
                   'definition': {'version': 1, 'expression': '原给付 × 实付保费 ÷ 应付保费'}}
        with self.assertRaisesRegex(ValueError, 'rate_table_artifact_reference_required'):
            task.submit_formula_draft([formula], [])
        wrong_segment = task.read_published_numeric_table(21, 'other-rate')
        formula['numeric_normalization_ids'] = [wrong_segment['normalization_id']]
        with self.assertRaisesRegex(ValueError, 'numeric_artifact_evidence_required'):
            task.submit_formula_draft([formula], [])
        del formula['numeric_normalization_ids']
        formula['definition']['lookups'] = [{'numeric_normalization_ids': [published['normalization_id']]}]
        self.assertEqual(task.submit_formula_draft([formula], [])['status'], 'accepted')
        saved_definition = task.draft['formulas'][0]['definition']
        self.assertEqual(saved_definition['numeric_artifacts'][0]['artifact_id'], 21)
        self.assertNotIn('numeric_normalization_ids', saved_definition['lookups'][0])
        self.assertEqual(saved_definition['lookups'][0]['numeric_artifacts'], saved_definition['numeric_artifacts'])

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
            request = {
                'document_id': 6, 'segments': [{
                    'id': 'cash', 'conditions': {'sex': 'F'},
                    'measure': {'quantity': 'cash_value', 'denominator': 'sum_assured',
                                'unit': '元', 'basis': '1000'},
                    'regions': [{'table_id': 'cash-1', 'mode': 'enumerated', 'columns': [1, 2],
                                 'row_axes': {'year': {'column': 0, 'integer': True}}}],
                }],
            }
            self.assertEqual(invoke['normalize_formula_table'](request)['reason'], 'evidence_reference_not_read')
            read = {'document_id': 6, 'page': 1, 'table_id': 'cash-1'}
            invoke['read_formula_layout']({**read, 'columns': [1, 2]})
            self.assertEqual(invoke['normalize_formula_table'](request)['next_read'],
                             {**read, 'rows': [0, 1], 'columns': [0, 1]})
            invoke['read_formula_layout']({**read, 'columns': [0, 1]})
            normalized = invoke['normalize_formula_table'](request)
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
            formula = {'document_id': 6, 'topic': '现金价值', 'title': '现金价值查表',
                       'source_text': '现金价值 31', 'review_status': 'supported',
                       'source_position': {'page': 1, 'location': {'bbox': [0, 1, 3, 4]},
                                           'result_location': {'text': '现金价值'}},
                       'definition': {'version': 1, 'cash_value_fit_ids': [fit['fit_id']],
                                      'cash_value_checks': [{'status': 'untrusted'}]},
                       'evidence': [{**read, 'reference': {'table_id': 'cash-1', 'row': 1, 'column': 1},
                                     'quote': '31', 'role': 'primary'}]}
            submit = invoke['submit_formula_draft']
            self.assertEqual(submit({'formulas': [{**formula, 'cash_value_fit_ids': [2]}],
                                     'coverage': []})['reason'], 'conflicting_cash_value_fit_ids')
            self.assertEqual(submit({'formulas': [formula], 'coverage': []})['status'], 'accepted')

        result = await self.run_task([cash], script)
        definition = result['draft']['formulas'][0]['definition']
        self.assertEqual(definition['cash_value_checks'], [result['cash_value_checks'][0]])
        self.assertNotIn('cash_value_fit_ids', definition)

    async def test_cash_directory_and_grid_resume_with_complete_read_scope(self):
        grid = [[['1', 1, 1]] * 30 for _ in range(30)]
        cash = document(6, 'cash_value_table', {
            'schema': 'mapping-input-v1', 'pages': [{'page': page} for page in range(1, 51)],
            'tables': [{'table_id': f'cash-{page}', 'page': page, 'column_count': 30, 'grid': grid}
                       for page in range(1, 51)],
        })
        cash['coverage'].update(status='complete', expected_pages=50, readable_pages=list(range(1, 51)))

        def script(message, invoke):
            read = invoke['read_formula_layout']
            catalog = read({'document_id': 6})
            self.assertLess(len(catalog['tables']), 50)
            pages = []
            while True:
                pages.extend(table['page'] for table in catalog['tables'])
                if not catalog['next_reads']:
                    break
                catalog = read(catalog['next_reads'][0])
            self.assertEqual(pages, list(range(1, 51)))
            for page in pages:
                args = {'document_id': 6, 'page': page}
                read(args)
                pending = [{**args, 'table_id': f'cash-{page}'}]
                while pending:
                    chunk = read(pending.pop())
                    self.assertLess(len(chunk['table']['grid']) * len(chunk['table']['grid'][0]), 900)
                    pending.extend(chunk['next_reads'])
            receipt = invoke['submit_formula_draft']({
                'formulas': [], 'coverage': [], 'complete_document_ids': [6],
            })
            self.assertTrue(receipt['reading_scope'][6]['complete'])

        await self.run_task([cash], script)

    async def test_two_batches_keep_conditions_and_merged_headers_separate(self):
        cash = document(6, 'cash_value_table', {
            'schema': 'mapping-input-v1', 'pages': [{'page': 1}],
            'contexts': [], 'tables': [{'table_id': 'cash', 'page': 1, 'column_count': 5,
                'grid': [
                    [['year', 2, 1], ['F', 1, 2], -1, ['M', 1, 2], -1],
                    [-1, ['20', 1, 1], ['21', 1, 1], ['20', 1, 1], ['21', 1, 1]],
                    [['1', 1, 1], ['0', 1, 1], ['11', 1, 1], ['100', 1, 1], ['110', 1, 1]],
                    [['2', 1, 1], ['22', 1, 1], ['23', 1, 1], ['130', 1, 1], ['—', 1, 1]],
                    [['3', 1, 1], ['40', 1, 1], ['41', 1, 1], ['160', 1, 1], ['170', 1, 1]],
                ]}],
        })

        def script(message, invoke):
            target = {'document_id': 6, 'page': 1, 'table_id': 'cash'}
            read = invoke['read_formula_layout']
            read({**target, 'rows': [0, 2], 'columns': [2, 5]})
            read({**target, 'rows': [2, 5]})
            normalize = invoke['normalize_formula_table']

            def bind(rows, columns):
                return normalize({'document_id': 6, 'segments': [{
                    'id': 'cash', 'conditions': {'pay_term': 3},
                    'measure': {'quantity': 'cash_value', 'denominator': 'annual_premium',
                                'unit': 'CNY', 'basis': 100},
                    'not_applicable': ['—'],
                    'regions': [{'table_id': 'cash', 'mode': 'cross', 'rows': rows, 'columns': columns,
                                 'row_axes': {'year': {'column': 0, 'integer': True}},
                                 'column_axes': {'sex': {'row': 0}, 'age': {'row': 1, 'integer': True}}}],
                }]})

            self.assertEqual(bind([2, 4], [2, 3])['next_read'],
                             {**target, 'rows': [0, 1], 'columns': [1, 2]})
            read({**target, 'rows': [0, 2], 'columns': [0, 2]})
            before = bind([2, 4], [1, 5])
            after = bind([4, 5], [1, 5])
            validate = invoke['validate_cash_value_fit']
            common = {'normalization_id': before['normalization_id'],
                      'additional_normalization_ids': [after['normalization_id']],
                      'axis': 'year', 'segment': 'cash', 'holdout': [2], 'absolute_tolerance': '1'}
            women = validate({**common, 'conditions': {'pay_term': 3, 'age': 20, 'sex': 'F'}})
            men = validate({**common, 'conditions': {'pay_term': 3, 'age': 20, 'sex': 'M'}})
            self.assertEqual(women['status'], 'outside_tolerance')
            self.assertEqual(women['checks'][0]['bracket'], ['1', '3'])
            self.assertEqual(women['checks'][0]['residual'], '-2')
            self.assertEqual(women['knots'][0]['value'], '0')
            self.assertEqual(men['status'], 'within_tolerance')
            self.assertEqual(men['checks'][0]['actual'], '130')
            self.assertEqual(men['measure']['denominator'], 'annual_premium')
            self.assertEqual(validate({**common, 'conditions': {'pay_term': 3, 'age': 21, 'sex': 'M'}})['reason'],
                             'unresolved_source_point')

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

        storage = create_autospec(MinioStorage, instance=True, spec_set=True)
        storage.get_if_present.return_value = {'body': body}
        documents = DocumentService('mysql://localhost/product', 'mysql://localhost/crawl', storage)

        terms = {**text_document(3, 'clause', 'for original read'),
                 'source_pdf_key': key, 'source_sha256': sha256(body).hexdigest()}
        output_dir = self.enterContext(tempfile.TemporaryDirectory())

        def script(message, invoke):
            original = invoke['read_formula_original']({'document_id': 3, 'page': 1})
            self.assertEqual(original['status'], 'read', original)
            self.assertTrue(original['native_text'])
            self.assertEqual(Path(original['image_path']).read_bytes()[:8], b'\x89PNG\r\n\x1a\n')

        await self.run_task([terms], script, output_dir=output_dir,
                            input_service=SimpleNamespace(documents=documents))
        storage.get_if_present.assert_awaited_once_with(key)
        storage.exists.assert_not_awaited()
        storage.get.assert_not_awaited()
