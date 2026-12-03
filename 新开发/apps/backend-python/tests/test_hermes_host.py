from contextlib import contextmanager
import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock, patch


def _tool(name, handler, properties):
    return {
        'schema': {
            'name': name,
            'description': name,
            'parameters': {'type': 'object', 'properties': properties, 'required': list(properties)},
        },
        'handler': handler,
    }


class HermesHostTests(unittest.TestCase):
    def test_reports_turn_exception_and_releases_agent_and_tools(self):
        from baoxian_api.agent_runtime import hermes_host

        registry = Mock()
        registry.get_entry.return_value = None
        factory = Mock()
        factory.return_value.run_conversation.side_effect = RuntimeError('controlled turn failure')
        tool = _tool('read_cell', lambda args: args, {'row': {'type': 'integer'}})

        with patch.object(hermes_host, '_load_hermes', return_value=(factory, registry)):
            result = hermes_host.run_hermes('Read row 2', 'Use the layout', {'model': 'local'}, 'test-1', [tool])

        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['error'], {'stage': 'turn', 'type': 'RuntimeError', 'message': 'controlled turn failure'})
        self.assertEqual(result['cleanup'], {'agent_closed': True, 'tools_released': True, 'errors': []})
        factory.return_value.run_conversation.assert_called_once_with(
            'Read row 2', system_message='Use the layout', task_id='test-1',
        )
        factory.return_value.close.assert_called_once_with()
        registry.deregister.assert_called_once_with('read_cell')

    def test_forwards_agent_options_and_preserves_caller_callbacks(self):
        from baoxian_api.agent_runtime import hermes_host

        registry = Mock()
        registry.get_entry.return_value = None
        started, completed = Mock(), Mock()
        config = {'enabled_toolsets': ['todo'], 'disabled_toolsets': ['web'],
                  'skip_context_files': False, 'skip_memory': False, 'save_trajectories': True,
                  'tool_start_callback': started, 'tool_complete_callback': completed}

        def make_agent(**options):
            self.assertEqual(options['enabled_toolsets'], ['todo', 'baoxian_task'])
            for option in ('disabled_toolsets', 'skip_context_files', 'skip_memory', 'save_trajectories'):
                self.assertEqual(options[option], config[option])
            options['tool_start_callback']('call-1', 'read_cell', {'row': 2})
            options['tool_complete_callback']('call-1', 'read_cell', {'row': 2}, '{"value":"42"}')
            agent = Mock()
            agent.run_conversation.return_value = {'completed': True, 'messages': [
                {'role': 'tool', 'tool_call_id': 'call-1', 'content': '[tool result pruned during compression]'},
            ]}
            return agent

        tool = _tool('read_cell', lambda args: args, {'row': {'type': 'integer'}})
        with patch.object(hermes_host, '_load_hermes', return_value=(make_agent, registry)):
            result = hermes_host.run_hermes('Read row 2', 'Use the layout', config, 'test-2', [tool])

        self.assertEqual(result['status'], 'completed', result)
        self.assertEqual(config['enabled_toolsets'], ['todo'])
        self.assertEqual(result['tool_calls'], [
            {'id': 'call-1', 'name': 'read_cell', 'arguments': {'row': 2}, 'result': {'value': '42'}},
        ])
        started.assert_called_once_with('call-1', 'read_cell', {'row': 2})
        completed.assert_called_once_with('call-1', 'read_cell', {'row': 2}, '{"value":"42"}')


@contextmanager
def loopback_model(replies):
    requests = []

    class Model(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append((self.path, self.headers.get('Authorization'), body))
            index = len(requests) - 1
            status, payload = replies(body) if callable(replies) else replies[min(index, len(replies) - 1)]
            if status == 200:
                payload = {
                    'id': f'completion-{index}', 'object': 'chat.completion', 'created': 1,
                    'model': 'baoxian-loopback',
                    'choices': [{'index': 0, 'message': {'role': 'assistant', **payload},
                                 'finish_reason': 'tool_calls' if 'tool_calls' in payload else 'stop'}],
                    'usage': {'prompt_tokens': 100, 'completion_tokens': 10, 'total_tokens': 110},
                }
            content_type = 'application/json'
            if status == 200 and body.get('stream'):
                raw = self._stream(payload)
                content_type = 'text/event-stream'
            else:
                raw = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _stream(self, completion):
            first_choice = completion['choices'][0]
            delta = first_choice['message']
            if 'tool_calls' in delta:
                delta['tool_calls'] = [dict(call, index=i) for i, call in enumerate(delta['tool_calls'])]
            header = {key: completion[key] for key in ('id', 'created', 'model')}
            header['object'] = 'chat.completion.chunk'
            chunks = [
                {**header, 'choices': [{'index': 0, 'delta': delta, 'finish_reason': None}]},
                {**header, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': first_choice['finish_reason']}],
                 'usage': completion['usage']},
            ]
            return (''.join(f'data: {json.dumps(chunk)}\n\n' for chunk in chunks) + 'data: [DONE]\n\n').encode()

    with ThreadingHTTPServer(('127.0.0.1', 0), Model) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port, requests
        finally:
            server.shutdown()
            thread.join()


@unittest.skipUnless(os.getenv('BAOXIAN_HERMES_SMOKE') == '1', 'requires the pinned isolated Hermes environment')
class RealHermesHostTests(unittest.TestCase):
    def _run(self, replies, tools, **agent_options):
        from baoxian_api.agent_runtime.hermes_host import run_hermes

        with loopback_model(replies) as (port, requests):
            result = run_hermes(
                'Read layout and submit the value.', 'Use only the supplied layout.',
                {'provider': 'custom', 'api_mode': 'chat_completions',
                 'base_url': f'http://127.0.0.1:{port}/v1',
                 'model': 'baoxian-loopback', 'api_key': 'loopback-fake-key',
                 'max_iterations': 6, 'run_budget_seconds': 60, **agent_options},
                't01-loopback', tools,
            )
        return result, requests

    def test_real_default_toolsets_include_native_and_project_tools(self):
        tool = _tool('read_cell', lambda args: args, {'row': {'type': 'integer'}})
        result, requests = self._run([(200, {'content': 'Done.'})], [tool])

        self.assertEqual(result['status'], 'completed', result)
        self.assertEqual(len(requests), 1)
        names = {tool['function']['name'] for tool in requests[0][2]['tools']}
        self.assertIn('read_cell', names)
        self.assertIn('todo_list', names)
        print(f'Default toolsets advertised {len(names)} tools, including read_cell and todo_list')

    def test_real_turn_reads_layout_and_submits_receipt(self):
        layout = {'schema': 'mapping-input-v1', 'document_type': 'cash_value',
                  'tables': [{'table_id': 'smoke-table', 'page': 2, 'grid': [[['42', 1, 1]]]}]}
        submissions = []

        def read_cell(args):
            table = layout['tables'][args['table']]
            return {'page': table['page'], 'value': table['grid'][0][0][0]}

        def submit(args):
            submissions.append(args)
            return {'accepted': True, **args}

        def call(call_id, name, args):
            return (200, {'content': None, 'tool_calls': [
                {'id': call_id, 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(args)}},
            ]})

        receipts = {'page': 2, 'value': '42'}
        result, requests = self._run([
            call('read-1', 'read_cell', {'table': 0}),
            call('submit-1', 'submit_layout_result', receipts),
            (200, {'content': 'Submitted.'}),
        ], [
            _tool('read_cell', read_cell, {'table': {'type': 'integer'}}),
            _tool('submit_layout_result', submit, {'page': {'type': 'integer'}, 'value': {'type': 'string'}}),
        ], enabled_toolsets=['todo'])

        self.assertEqual(result['status'], 'completed', result)
        self.assertEqual(result['task_id'], 't01-loopback')
        self.assertEqual(result['turn']['final_response'], 'Submitted.')
        self.assertEqual(result['cleanup'], {'agent_closed': True, 'tools_released': True, 'errors': []})
        self.assertEqual(result['tool_calls'], [
            {'id': 'read-1', 'name': 'read_cell', 'arguments': {'table': 0}, 'result': receipts},
            {'id': 'submit-1', 'name': 'submit_layout_result', 'arguments': receipts,
             'result': {'accepted': True, **receipts}},
        ])
        from tools.registry import registry

        self.assertIsNone(registry.get_entry('read_cell'))
        self.assertIsNone(registry.get_entry('submit_layout_result'))
        self.assertEqual(submissions, [receipts])
        self.assertEqual(len(requests), 3)
        for path, auth, body in requests:
            self.assertEqual((path, auth), ('/v1/chat/completions', 'Bearer loopback-fake-key'))
            self.assertEqual(body['model'], 'baoxian-loopback')
            self.assertEqual({tool['function']['name'] for tool in body['tools']},
                             {'todo_list', 'read_cell', 'submit_layout_result'})
        messages = requests[0][2]['messages']
        self.assertTrue(any('Use only the supplied layout.' in str(message['content']) for message in messages))
        self.assertTrue(any(message['content'] == 'Read layout and submit the value.' for message in messages))
        returned = next(message for message in requests[1][2]['messages'] if message['role'] == 'tool')
        self.assertEqual((returned['tool_call_id'], json.loads(returned['content'])), ('read-1', receipts))
        print(json.dumps(result, ensure_ascii=False))

    def test_real_turn_reports_provider_failure_and_cleans_up(self):
        result, requests = self._run([(400, {'error': {'message': 'controlled failure'}})], [], enabled_toolsets=[])

        self.assertEqual(len(requests), 1, result)
        self.assertFalse(requests[0][2].get('tools'))
        self.assertEqual(result['status'], 'failed', result)
        self.assertEqual(result['turn']['error'], 'HTTP 400: controlled failure')
        self.assertEqual(result['turn']['failure_reason'], 'format_error')
        self.assertIs(result['turn']['failure_retryable'], False)
        self.assertEqual(result['tool_calls'], [])
        self.assertEqual(result['cleanup'], {'agent_closed': True, 'tools_released': True, 'errors': []})
        print(json.dumps(result, ensure_ascii=False))
