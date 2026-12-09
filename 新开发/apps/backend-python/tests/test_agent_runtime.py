import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from test_numeric_agent_eval import REAL_INPUT_ENVS, bind_inputs, load_cases, load_json, score_case, source_key


def _case(case_id, group='controlled'):
    return next(case for case in load_cases(group) if case['case_id'] == case_id)


def _enumeration_args(version_id, evidence):
    return {
        'version_id': version_id,
        'segments': [{
            'id': 'benefits',
            'measure': {'quantity': 'sum_assured', 'denominator': 'annual_premium', 'basis': 10000, 'unit': 'CNY'},
            'regions': [{
                'table_id': 'rate-enum', 'mode': 'enumerated', 'rows': [1, 4], 'columns': [3, 4],
                'row_axes': {
                    'age': {'column': 0, 'integer': True}, 'payment_years': {'column': 2, 'integer': True},
                    'sex': {'column': 1, 'values': {'Female': 'female', 'Male': 'male'}},
                },
            }],
            'not_applicable': ['-'],
        }],
        'unresolved': [{
            'table_id': 'rate-enum', 'rows': [2, 3], 'columns': [3, 4],
            'reason': 'Conflicting sex labels', 'candidates': ['female', 'male'],
            'unknown_conditions': ['sex'], 'evidence': [evidence],
        }],
    }


def _score(case, report):
    submission = report['submission']
    target = {source_key(row['source']) for row in case['expected']['observations']}
    rows = [
        {**row, 'pdf_regions': row['evidence'], 'layout_revision': submission['version_id']}
        for row in submission['result']['observations']
        if case['group'] == 'controlled' or source_key(row['source']) in target
    ]
    revisions = {}
    for previous, revision in zip(report['versions'], report['versions'][1:]):
        table_ids = {change['table_id'] for change in revision['changes'] if 'table_id' in change}
        for change in revision['changes']:
            if 'context_id' in change:
                table_ids.update(ref['table_id'] for ref in revision['evidence'] if 'table_id' in ref)
                table_ids.update(ref['table_id'] for ref in change['updates'].get('relations', []))
        revisions[revision['version_id']] = {
            'base_layout_version': previous['base_version_id'], 'table_ids': sorted(table_ids),
            'pdf_regions': revision['evidence'],
        }
    return score_case(case, {
        'source_sha256': submission['source_sha256'], 'base_layout_version': submission['base_version_id'],
        'observations': rows, 'revisions': revisions,
    })


class NumericTableRuntimeTests(unittest.TestCase):
    def test_layout_summary_preserves_structure_status_and_continuation_candidates(self):
        from baoxian_api.agent_runtime.runtime import run_numeric_table_task

        pdf, layout_path = bind_inputs(_case('controlled-continuation'))
        layout = load_json(layout_path)
        candidate_table = layout['tables'][-1]
        candidate_table.update(continuation_of=None, continuation_status='ambiguous',
                               continuation_candidates=['cash-p1', 'cash-p2'])

        def loop(task_message, system_message, provider_config, task_id, tools):
            describe = next(tool['handler'] for tool in tools if tool['schema']['name'] == 'describe_numeric_layout')
            linked, = describe({'page': 2})['tables']
            candidate, = describe({'page': 3})['tables']
            self.assertEqual(linked['continuation_of'], 'cash-p1')
            self.assertEqual(candidate['structure_status'], candidate_table['structure_status'])
            self.assertEqual(candidate['continuation_status'], 'ambiguous')
            self.assertEqual(candidate['continuation_candidates'], ['cash-p1', 'cash-p2'])
            self.assertNotIn('grid', candidate)
            return {'status': 'completed', 'turn': {'completed': True}, 'tool_calls': []}

        with tempfile.TemporaryDirectory() as directory:
            with patch('baoxian_api.agent_runtime.runtime.run_hermes', side_effect=loop):
                report = run_numeric_table_task(task_id='summary', goal='Review table scope.', pdf=pdf,
                                                layout=layout, task_dir=directory, provider_config={})
        self.assertEqual(report['status'], 'incomplete')

    def test_registered_tools_submit_partial_result_and_read_back(self):
        from baoxian_api.agent_runtime.runtime import read_numeric_table_task, run_numeric_table_task

        case = _case('controlled-enumeration')
        pdf, layout = bind_inputs(case)
        calls = []

        def loop(task_message, system_message, provider_config, task_id, tools):
            self.assertEqual(task_message, 'Normalize the benefit table.')
            self.assertEqual(provider_config, {'model': 'fake'})
            self.assertEqual(task_id, 'partial-enum')
            self.assertIn('describe_numeric_layout', system_message)
            self.assertNotIn('7721', system_message)
            handlers = {tool['schema']['name']: tool['handler'] for tool in tools}

            def call(name, **args):
                result = handlers[name](args)
                calls.append({'name': name, 'arguments': args, 'result': result})
                return result

            summary = call('describe_numeric_layout', page=1)
            self.assertNotIn('grid', summary['tables'][0])
            table = call('read_numeric_table', table_id='rate-enum', rows=[2, 3], columns=[3, 4])
            self.assertEqual(table['grid'][0][0][0], '7721')
            evidence = {'page': 1, 'bbox': [35, 42, 175, 51]}
            region = call('read_numeric_pdf_region', **evidence)
            self.assertIn('female', region['text'].lower())
            invalid = call('submit_numeric_table_result', conversion_id='unknown')
            self.assertEqual(invalid['error']['message'], 'unknown_conversion_id')
            conversion = call('convert_numeric_tables', **_enumeration_args(summary['version_id'], evidence))
            self.assertEqual(conversion['status'], 'partial')
            self.assertEqual(conversion['observation_count'], 3)
            call('submit_numeric_table_result', conversion_id=conversion['conversion_id'], evidence=[evidence])
            return {'status': 'completed', 'turn': {'completed': True}, 'tool_calls': calls}

        with tempfile.TemporaryDirectory() as directory:
            task_dir = Path(directory) / 'task'
            with patch('baoxian_api.agent_runtime.runtime.run_hermes', side_effect=loop):
                result = run_numeric_table_task(task_id='partial-enum', goal='Normalize the benefit table.',
                                                pdf=pdf, layout=layout, task_dir=task_dir,
                                                provider_config={'model': 'fake'})
            self.assertEqual(result, read_numeric_table_task(pdf=pdf, layout=layout, task_dir=task_dir))
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['hermes']['tool_calls'], calls)
        submitted = result['submission']
        self.assertEqual(submitted['source_sha256'], case['input']['pdf_sha256'])
        score = _score(case, result)
        self.assertEqual(score['score'], 1, score)

    def test_prepare_rejects_mismatched_pdf_without_starting_hermes(self):
        from baoxian_api.agent_runtime.runtime import run_numeric_table_task

        pdf, _ = bind_inputs(_case('controlled-continuation'))
        _, layout = bind_inputs(_case('controlled-enumeration'))
        with tempfile.TemporaryDirectory() as directory:
            task_dir = Path(directory) / 'task'
            with patch('baoxian_api.agent_runtime.runtime.run_hermes') as host:
                result = run_numeric_table_task(task_id='mismatch', goal='Normalize.', pdf=pdf, layout=layout,
                                                task_dir=task_dir, provider_config={})
            host.assert_not_called()
            self.assertFalse(task_dir.exists())
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['error'], {'stage': 'prepare', 'type': 'ValueError', 'message': 'file_hash_mismatch'})


def _replay(case, task_dir, steps, *, fail=False):
    """Send scripted decisions to a real Hermes turn using loopback Chat Completions."""
    from baoxian_api.agent_runtime.runtime import run_numeric_table_task

    pdf, layout = bind_inputs(case)
    requests = []
    handler_errors = []

    class Model(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            index = len(requests)
            requests.append(body)
            code, content_type = 200, 'application/json'
            try:
                if fail:
                    code, payload = 400, {'error': {'message': 'controlled failure'}}
                else:
                    payload = self.completion(body, index)
                    if body.get('stream'):
                        content_type = 'text/event-stream'
            except Exception as exc:
                handler_errors.append(exc)
                code, payload = 400, {'error': {'message': str(exc)}}
            raw = payload.encode() if isinstance(payload, str) else json.dumps(payload).encode()
            self.send_response(code)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def completion(self, body, index):
            message = {'role': 'assistant', 'content': 'Submitted.'}
            reason = 'stop'
            if index < len(steps):
                receipts = {
                    int(item['tool_call_id'].removeprefix('step-')): json.loads(item['content'])
                    for item in body['messages'] if item['role'] == 'tool'
                }
                name, args = steps[index]
                call = {'id': f'step-{index}', 'type': 'function', 'function': {
                    'name': name, 'arguments': json.dumps(args(receipts) if callable(args) else args),
                }}
                message.update(content=None, tool_calls=[call])
                reason = 'tool_calls'
            header = {'id': f'completion-{index}', 'created': 1, 'model': 'baoxian-loopback'}
            if not body.get('stream'):
                return {**header, 'object': 'chat.completion', 'choices': [
                    {'index': 0, 'message': message, 'finish_reason': reason},
                ]}
            if reason == 'tool_calls':
                call['index'] = 0
            chunks = [
                {**header, 'object': 'chat.completion.chunk', 'choices': [
                    {'index': 0, 'delta': delta, 'finish_reason': finish},
                ]}
                for delta, finish in ((message, None), ({}, reason))
            ]
            return ''.join(f'data: {json.dumps(chunk)}\n\n' for chunk in chunks) + 'data: [DONE]\n\n'

    with ThreadingHTTPServer(('127.0.0.1', 0), Model) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            report = run_numeric_table_task(
                task_id=case['case_id'], goal=case['review'], pdf=pdf, layout=layout, task_dir=task_dir,
                provider_config={
                    'provider': 'custom', 'model': 'baoxian-loopback', 'api_key': 'loopback-fake-key',
                    'api_mode': 'chat_completions', 'base_url': f'http://127.0.0.1:{server.server_port}/v1',
                    'enabled_toolsets': [], 'max_iterations': len(steps) + 3, 'run_budget_seconds': 60,
                },
            )
        finally:
            server.shutdown()
            thread.join()
    if handler_errors:
        raise handler_errors[0]
    return report, requests


@unittest.skipUnless(os.getenv('BAOXIAN_HERMES_SMOKE') == '1', 'requires the pinned isolated Hermes environment')
class RealNumericTableRuntimeTests(unittest.TestCase):
    def _task_dir(self, case, suffix=''):
        # The smoke harness sets cwd to a new run directory. Preserve the
        # local read-back files and receipts there for inspection.
        return Path.cwd() / 'tasks' / (case['case_id'] + suffix)

    def _check_replay(self, case, steps, expected_status, expected_scores):
        from baoxian_api.agent_runtime.runtime import read_numeric_table_task

        task_dir = self._task_dir(case)
        report, requests = _replay(case, task_dir, steps)
        self.assertEqual(report['status'], expected_status, report)
        self.assertEqual(report['hermes']['status'], 'completed', report)
        self.assertTrue(report['submitted_this_run'])
        self.assertEqual(report['hermes']['cleanup'], {'agent_closed': True, 'tools_released': True, 'errors': []})
        calls = report['hermes']['tool_calls']
        self.assertEqual([call['name'] for call in calls], [name for name, _ in steps])
        self.assertEqual(len(requests), len(steps) + 1)
        self.assertEqual({schema['function']['name'] for schema in requests[0]['tools']}, {
            'describe_numeric_layout', 'read_numeric_table', 'read_numeric_pdf_region',
            'revise_numeric_layout', 'convert_numeric_tables', 'submit_numeric_table_result',
        })
        for index, call in enumerate(calls):
            message = requests[index + 1]['messages'][-1]
            self.assertEqual(message['tool_call_id'], call['id'])
            self.assertEqual(json.loads(message['content']), call['result'])
        pdf, layout = bind_inputs(case)
        self.assertEqual(report, read_numeric_table_task(pdf=pdf, layout=layout, task_dir=task_dir))
        score = _score(case, report)
        self.assertEqual(score['score'], 1, score)
        self.assertEqual(len(score['checks']), expected_scores, score)
        print(f"{case['case_id']} {report['status']} score={score['score']} checks={len(score['checks'])}")
        return report

    def test_real_hermes_delivers_verified_rows_with_unresolved_scope(self):
        case = _case('controlled-enumeration')
        evidence = {'page': 1, 'bbox': [35, 42, 175, 51]}
        steps = [
            ('describe_numeric_layout', {'page': 1}),
            ('read_numeric_pdf_region', evidence),
            ('convert_numeric_tables', lambda receipts: _enumeration_args(receipts[0]['version_id'], evidence)),
            ('submit_numeric_table_result', lambda receipts: {'conversion_id': receipts[2]['conversion_id']}),
        ]
        report = self._check_replay(case, steps, 'partial', 3)
        submission = report['submission']['result']
        self.assertEqual(len(submission['unresolved']), 1)
        self.assertEqual(submission['unresolved'][0]['candidates'], ['female', 'male'])
        self.assertEqual(submission['unresolved'][0]['evidence'], [evidence])

    def test_real_hermes_restores_cell_and_combines_continuations(self):
        case = _case('controlled-continuation')
        evidence = {'page': 3, 'bbox': [139, 111, 158, 121], 'table_id': 'cash-p3'}

        def convert(receipts):
            def region(page, rows, **extra):
                return {
                    'table_id': f'cash-p{page}', 'mode': 'cross', 'rows': rows, 'columns': [1, 2],
                    'row_axes': {'policy_year': {'column': 0, 'integer': True}},
                    'column_axes': {'age': {'row': 0, 'values': {'Age 30': 30}}},
                    **extra,
                }

            return {'version_id': receipts[3]['version_id'], 'segments': [{
                'id': 'continued',
                'conditions': {'sex': 'male', 'payment_years': 3, 'coverage_years': 10},
                'measure': {'quantity': 'cash_value', 'denominator': 'annual_premium', 'basis': 10000, 'unit': 'CNY'},
                'regions': [
                    region(1, [1, 3]), region(2, [0, 2], header={'table_id': 'cash-p1'}),
                    region(3, [0, 3], exclude_rows=[0], evidence=[evidence]),
                ],
            }]}

        steps = [
            ('describe_numeric_layout', {}),
            ('read_numeric_table', {'table_id': 'cash-p3', 'rows': [1, 3], 'columns': [1, 2]}),
            ('read_numeric_pdf_region', {'page': evidence['page'], 'bbox': evidence['bbox']}),
            ('revise_numeric_layout', lambda receipts: {
                'parent_version_id': receipts[0]['version_id'],
                'changes': [{'table_id': 'cash-p3', 'cell': [1, 1], 'value': [receipts[2]['text'].strip(), 1, 1]}],
                'evidence': [evidence],
            }),
            ('read_numeric_table', lambda receipts: {
                'table_id': 'cash-p3', 'rows': [1, 3], 'columns': [1, 2], 'version_id': receipts[3]['version_id'],
            }),
            ('convert_numeric_tables', convert),
            ('submit_numeric_table_result', lambda receipts: {'conversion_id': receipts[5]['conversion_id']}),
        ]
        report = self._check_replay(case, steps, 'completed', 8)
        calls = report['hermes']['tool_calls']
        self.assertIsNone(calls[1]['result']['grid'][0][0])
        self.assertEqual(calls[4]['result']['grid'][0][0], ['424', 1, 1])
        self.assertEqual(report['submission']['version_id'], calls[3]['result']['version_id'])

    def test_real_hermes_reports_failure_and_missing_submission(self):
        from baoxian_api.agent_runtime.runtime import read_numeric_table_task

        case = _case('controlled-enumeration')
        for fail in (False, True):
            task_dir = self._task_dir(case, f'-failure-{fail}')
            report, requests = _replay(case, task_dir, [], fail=fail)
            pdf, layout = bind_inputs(case)
            self.assertEqual(report, read_numeric_table_task(pdf=pdf, layout=layout, task_dir=task_dir))
            self.assertEqual(len(requests), 1)
            self.assertIsNone(report['submission'])
            if fail:
                self.assertEqual(report['status'], 'failed', report)
                self.assertEqual(report['hermes']['turn']['error'], 'HTTP 400: controlled failure')
            else:
                self.assertEqual(report['status'], 'incomplete', report)
                self.assertEqual(report['error']['message'], 'no_result_submitted')

    @unittest.skipUnless(any(os.getenv(name) for name in REAL_INPUT_ENVS), 'requires the real #378 PDF and layout')
    def test_real_hermes_rechecks_and_revises_aia_378_page_two(self):
        case = _case('378-p2-side-by-side', 'real')
        male_box = [176.5, 481, 395, 494]
        female_box = [991, 481, 1210, 494]

        def table(receipts, index):
            return receipts[0]['tables'][index]['table_id']

        def revise(receipts):
            return {
                'parent_version_id': receipts[0]['version_id'],
                'changes': [{'context_id': 'c9', 'updates': {
                    'text': receipts[3]['text'], 'bbox': female_box,
                    'relations': [{'table_id': table(receipts, 1), 'position': 'before'}],
                }}],
                'evidence': [
                    {'page': 2, 'table_id': table(receipts, index), 'bbox': box}
                    for index, box in enumerate((male_box, female_box))
                ],
            }

        def convert(receipts):
            return {'version_id': receipts[4]['version_id'], 'segments': [
                {'id': sex, 'conditions': {'sex': sex, 'payment_years': 0, 'coverage_years': 25},
                 'measure': {'quantity': 'cash_value', 'denominator': 'annual_premium', 'basis': 1000, 'unit': 'CNY'},
                 'evidence': [receipt], 'regions': [{
                     'table_id': table(receipts, index), 'mode': 'cross', 'rows': [1, 27], 'columns': [1, 19],
                     'row_axes': {'policy_year': {'column': 0, 'integer': True}},
                     'column_axes': {'age': {'row': 0, 'integer': True}},
                 }]}
                for index, (sex, receipt) in enumerate(zip(('male', 'female'), receipts[4]['evidence']))
            ]}

        steps = [
            ('describe_numeric_layout', {'page': 2}),
            ('read_numeric_table', lambda receipts: {'table_id': table(receipts, 0), 'rows': [0, 3]}),
            ('read_numeric_pdf_region', {'page': 2, 'bbox': male_box}),
            ('read_numeric_pdf_region', {'page': 2, 'bbox': female_box}),
            ('revise_numeric_layout', revise),
            ('describe_numeric_layout', lambda receipts: {'page': 2, 'version_id': receipts[4]['version_id']}),
            ('convert_numeric_tables', convert),
            ('submit_numeric_table_result', lambda receipts: {
                'conversion_id': receipts[6]['conversion_id'], 'evidence': receipts[4]['evidence'],
            }),
        ]
        report = self._check_replay(case, steps, 'completed', 2)
        calls = report['hermes']['tool_calls']
        self.assertIn('男', calls[2]['result']['text'])
        self.assertIn('女', calls[3]['result']['text'])
        original, revised = (next(context for context in calls[index]['result']['contexts']
                                  if context['context_id'] == 'c9') for index in (0, 5))
        left, right = (table({0: calls[0]['result']}, index) for index in range(2))
        self.assertEqual(original['relations'][0]['table_id'], left)
        self.assertEqual(revised['relations'][0]['table_id'], right)
        self.assertEqual(report['submission']['version_id'], calls[5]['result']['version_id'])
