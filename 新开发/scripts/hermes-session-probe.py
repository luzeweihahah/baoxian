"""Verify Hermes native session replay with two Python processes and a loopback model."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


PIN = '04be1bc06ba9fb3a7326679b0036bb65daaeda85'
SOURCE_HASHES = {
    'run_agent.py': 'aa83627f2afaf35a12b6b905a07de31c96e825dc0fa22cb8533b0300135dbd2d',
    'agent/turn_facade.py': '3004cba9a6715a25d8abca35a615da191a8205f9172a0f22dabc66222ada6232',
    'persistence_assembly.py': 'c8e2502953355e25f0aa8b51da02d609c60f436e8aefd204f2b343849fc7d1c1',
}
SESSION = 'ac03-existing'
FRESH = 'ac03-new'
MISSING = 'ac03-unknown'
TOOL = 'ac03_lookup_sample'
CALL = 'call_ac03_basis'
INPUT = {'sample': 'fixture-17'}
EVIDENCE = {'amount': '42.00', 'reference': {'table': 'fixture-17', 'page': 3, 'cell': 'B4'}}
FIRST = 'What is the amount and its source?'
FOLLOWUP = 'Which table did you just use?'
FAILED = 'Controlled model error.'


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def tool_evidence(messages):
    calls = [(index, call) for index, message in enumerate(messages)
             for call in message.get('tool_calls', []) or []]
    results = [(index, message) for index, message in enumerate(messages) if message['role'] == 'tool']
    require(len(calls) == len(results) == 1, 'expected exactly one assistant call and one tool result')
    call_index, call = calls[0]
    result_index, result = results[0]
    require(messages[call_index]['role'] == 'assistant' and call_index + 1 == result_index,
            'the tool result must immediately follow its assistant call')
    require(call['id'] == result['tool_call_id'] == CALL, 'tool call/result ID mismatch')
    require(call['function']['name'] == TOOL and json.loads(call['function']['arguments']) == INPUT,
            'tool name or arguments changed')
    payload = json.loads(result['content'])
    require(payload == EVIDENCE, 'tool result or evidence reference changed')
    return payload


def isolated(messages):
    require(all(message['role'] != 'tool' and not message.get('tool_calls')
                and EVIDENCE['reference']['table'] not in str(message.get('content'))
                and message.get('content') != FIRST for message in messages), 'old session leaked')


def replay(store, session_id):
    from persistence.conversation.messages import ConversationRequest

    if store.sessions.get(session_id) is None:
        raise LookupError(f'Unknown session: {session_id}')
    return [row.as_openai_message() for row in store.messages.read_conversation(
        session_id, ConversationRequest(repair_alternation=True, include_row_ids=True),
    )]


def run_turn(store, port, session_id, question, *, tools=(), history=None):
    from run_agent import AIAgent

    agent = AIAgent(
        model='ac03-loopback', provider='custom', api_mode='chat_completions',
        base_url=f'http://127.0.0.1:{port}/v1', api_key='probe-only',
        persistence=store, session_id=session_id, enabled_toolsets=list(tools),
        max_iterations=4, run_budget_seconds=30, quiet_mode=True, skip_memory=True,
        skip_context_files=True, skip_background_review=True,
    )
    try:
        return agent.run_conversation(
            question, system_message='Use only the supplied sample evidence.',
            conversation_history=history, task_id=f'ac03-{session_id}-{question}',
        )
    finally:
        agent.close()


def end_reason(store, session_id):
    row = store.sessions.get(session_id)
    require(row is not None and row.ended_at is not None and row.end_reason == 'agent_close',
            f'{session_id}: close did not mark the session ended')
    return row.end_reason


def first_turn(store, port):
    from tools.registry import registry

    calls = []

    def lookup(arguments):
        calls.append(arguments)
        require(arguments == INPUT, 'fixture arguments differ')
        return json.dumps(EVIDENCE)

    registry.register(TOOL, TOOL, {
        'name': TOOL, 'description': 'Read the AC-03 fixture table.',
        'parameters': {'type': 'object', 'properties': {'sample': {'type': 'string'}},
                       'required': ['sample']},
    }, lookup)
    try:
        result = run_turn(store, port, SESSION, FIRST, tools=[TOOL])
    finally:
        registry.deregister(TOOL)
    require(result.get('completed') is True, f'first turn failed: {result.get("error")}')
    require(calls == [INPUT], 'the real registered handler must run exactly once')
    history = replay(store, SESSION)
    require([row['role'] for row in history] == ['user', 'assistant', 'tool', 'assistant']
            and history[0]['content'] == FIRST and history[-1]['content'] == 'The sample amount is 42.00.',
            'upstream transcript did not preserve the first exchange')
    return {'closed': end_reason(store, SESSION), 'calls': calls, 'receipt': tool_evidence(history),
            'history': history}


def second_turn(store, port):
    from tools.registry import registry

    require(registry.get_entry(TOOL) is None, 'the first process tool registration leaked')
    closed = end_reason(store, SESSION)
    prior = replay(store, SESSION)
    receipt = tool_evidence(prior)
    try:
        replay(store, MISSING)
    except LookupError as error:
        missing = str(error)
    else:
        raise AssertionError('unknown ID was accepted as a resume')
    require(store.sessions.get(FRESH) is None, 'fresh session already exists')
    store.sessions.reopen(SESSION)
    require(store.sessions.get(SESSION).ended_at is None, 'session did not reopen')
    result = run_turn(store, port, SESSION, FOLLOWUP, history=prior)
    require(result.get('completed') is True and result.get('final_response') == 'Table fixture-17.',
            f'resumed turn failed: {result.get("error") or result.get("final_response")}')
    history = replay(store, SESSION)
    require(history[:len(prior)] == prior, 'replay duplicated or changed earlier rows')
    require([(row['role'], row['content']) for row in history[len(prior):]] ==
            [('user', FOLLOWUP), ('assistant', 'Table fixture-17.')], 'unexpected resume append')
    tool_evidence(history)

    fresh = run_turn(store, port, FRESH, FOLLOWUP)
    require(fresh.get('completed') is True and fresh.get('final_response') == 'No prior table.',
            'new session unexpectedly recalled a table')
    fresh_history = replay(store, FRESH)
    isolated(fresh_history)

    failed = run_turn(store, port, 'ac03-provider-error', FAILED)
    require(failed.get('failed') is True and failed.get('failure_reason') == 'format_error'
            and 'controlled error' in str(failed.get('error')), f'unexpected provider failure: {failed}')
    require(replay(store, SESSION) == history, 'a different session changed the resumed transcript')
    return {'closed_before_resume': closed, 'closed_after_resume': end_reason(store, SESSION),
            'prior_history': prior, 'history': history, 'receipt': receipt, 'fresh_history': fresh_history,
            'missing': missing, 'provider_failure': {key: failed.get(key) for key in
                                                     ('error', 'failure_reason', 'failure_retryable')}}


def socket_guard(event, args):
    if event == 'socket.getaddrinfo':
        host = args[0]
    elif event == 'socket.connect' and isinstance(args[1], tuple):
        host = args[1][0]
    else:
        return
    if host not in (None, '127.0.0.1', '::1', 'localhost'):
        raise PermissionError(f'Probe blocked non-loopback network access: {host}')


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')


def worker(args):
    home = Path.cwd() / 'hermes-home'
    require(os.environ.get('HERMES_HOME') == str(home) and home.is_dir() and args.port,
            'start this worker through the probe entry point')
    sys.addaudithook(socket_guard)
    sys.path.insert(0, str(args.source))
    if args.deps:
        sys.path.insert(1, str(args.deps))
    from persistence_assembly import open_persistence, profile_scope

    with open_persistence(profile_scope(), eager=True) as store:
        turn = first_turn if args.phase == 'first' else second_turn
        result = turn(store, args.port)
    write_json(Path(f'{args.phase}.json'), {'pid': os.getpid(), **result})


def run_probe(args):
    for filename, expected in SOURCE_HASHES.items():
        data = (args.source / filename).read_bytes().replace(b'\r\n', b'\n')
        require(hashlib.sha256(data).hexdigest() == expected, f'{filename} differs from {PIN}')

    work = args.run_dir
    work.mkdir(parents=True, exist_ok=False)
    home = work / 'hermes-home'
    home.mkdir()
    (home / 'config.yaml').write_text(
        "tools:\n  tool_search:\n    enabled: 'off'\n"
        "model:\n  context_length: 65536\n"
        "memory:\n  memory_enabled: false\n  user_profile_enabled: false\n"
        "auxiliary:\n  background_review:\n    enabled: false\n  title_generation:\n    enabled: false\n",
        encoding='utf-8',
    )
    inherited = ('PATH', 'PATHEXT', 'SYSTEMDRIVE', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'LANG', 'LC_ALL')
    env = {key: os.environ[key] for key in inherited if key in os.environ}
    env.update({key: str(work) for key in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'TEMP', 'TMP')})
    env.update(HERMES_HOME=str(home), HERMES_DISABLE_LAZY_INSTALLS='1')

    requests = []

    class Model(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append({'path': self.path, 'body': body})
            index = len(requests)
            if body['messages'][-1].get('content') == FAILED:
                return self.respond(400, {'error': {'message': 'controlled error'}})
            if index == 1:
                message = {'content': None, 'tool_calls': [
                    {'id': CALL, 'type': 'function',
                     'function': {'name': TOOL, 'arguments': json.dumps(INPUT)}},
                ]}
            elif index == 2:
                message = {'content': 'The sample amount is 42.00.'}
            else:
                table = next((json.loads(row['content'])['reference']['table']
                              for row in body['messages'] if row['role'] == 'tool'), None)
                message = {'content': f'Table {table}.' if table else 'No prior table.'}
            header = {'id': f'completion-{index}', 'created': 1, 'model': 'ac03-loopback'}
            finish = 'tool_calls' if 'tool_calls' in message else 'stop'
            usage = {'prompt_tokens': 100, 'completion_tokens': 10, 'total_tokens': 110}
            message = {'role': 'assistant', **message}
            if body.get('stream'):
                if 'tool_calls' in message:
                    message['tool_calls'] = [dict(call, index=i) for i, call in enumerate(message['tool_calls'])]
                chunks = [
                    {'choices': [{'index': 0, 'delta': message, 'finish_reason': None}]},
                    {'choices': [{'index': 0, 'delta': {}, 'finish_reason': finish}], 'usage': usage},
                ]
                data = ''.join(f'data: {json.dumps(dict(header, object="chat.completion.chunk", **chunk))}\n\n'
                               for chunk in chunks) + 'data: [DONE]\n\n'
                return self.respond(200, data, 'text/event-stream')
            return self.respond(200, {
                **header, 'object': 'chat.completion', 'usage': usage,
                'choices': [{'index': 0, 'message': message, 'finish_reason': finish}],
            })

        def respond(self, status, data, content_type='application/json'):
            raw = (json.dumps(data) if content_type == 'application/json' else data).encode()
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    with ThreadingHTTPServer(('127.0.0.1', 0), Model) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for phase in ('first', 'second'):
                cmd = [sys.executable, '-I', '-B', '-X', 'utf8', str(Path(__file__).resolve()),
                       '--source', str(args.source), '--phase', phase, '--port', str(server.server_port)]
                if args.deps:
                    cmd.extend(['--deps', str(args.deps)])
                subprocess.run(cmd, cwd=work, env=env, check=True, timeout=90)
        finally:
            server.shutdown()
            thread.join()
            write_json(work / 'requests.json', requests)

    first = json.loads((work / 'first.json').read_bytes())
    second = json.loads((work / 'second.json').read_bytes())
    require(first['pid'] != second['pid'], 'workers must be independent processes')
    require(first['history'] == second['prior_history'], 'history changed between processes')
    require((home / 'state.db').is_file(), 'native SQLite store not found')
    require(len(requests) == 5 and all(row['path'] == '/v1/chat/completions' for row in requests),
            'unexpected loopback request sequence')
    first_request, tool_result, resumed, fresh, _ = [row['body'] for row in requests]
    require(TOOL in {item['function']['name'] for item in first_request['tools']},
            'fixture tool was not advertised')
    tool_evidence(tool_result['messages'])
    tool_evidence(resumed['messages'])
    isolated(fresh['messages'])
    print(f'PASS Hermes {PIN}, Python {sys.version.split()[0]}')
    print(f'PIDs {first["pid"]} -> {second["pid"]}, rows {len(first["history"])} -> {len(second["history"])}')
    print(f'Five loopback model requests, evidence {second["receipt"]}, failure {second["provider_failure"]}')
    print(f'Probe artifacts: {work}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=lambda value: Path(value).resolve(), required=True)
    parser.add_argument('--deps', type=lambda value: Path(value).resolve(),
                        help='Optional site-packages from a separate Hermes environment')
    parser.add_argument('--run-dir', type=lambda value: Path(value).resolve(), help='New directory for probe artifacts')
    parser.add_argument('--phase', choices=['first', 'second'], help=argparse.SUPPRESS)
    parser.add_argument('--port', type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.phase:
        worker(args)
    elif args.run_dir:
        run_probe(args)
    else:
        parser.error('--run-dir is required')


if __name__ == '__main__':
    main()
