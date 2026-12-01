"""Synchronous host for Hermes snapshot 04be1bc06ba9fb3a7326679b0036bb65daaeda85."""

import json
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from threading import Lock
from typing import Any, TypedDict


class ToolDefinition(TypedDict):
    schema: dict[str, Any]
    handler: Callable[[dict[str, Any]], Any]


_TOOLSET = 'baoxian_task'
# The upstream tool registry is process-wide. Keep task handlers registered
# until the conversation and agent cleanup finish.
_REGISTRY_LOCK = Lock()
_TURN_FIELDS = (
    'final_response', 'api_calls', 'completed', 'failed', 'partial', 'interrupted',
    'turn_exit_reason', 'error', 'failure_reason', 'failure_retryable', 'cleanup_errors',
    'session_id', 'model', 'requested_model', 'served_model', 'provider',
)


def _load_hermes():
    from run_agent import AIAgent
    from tools.registry import registry

    return AIAgent, registry


def _json_handler(handler):
    def execute(arguments):
        return json.dumps(handler(arguments), ensure_ascii=False, allow_nan=False)

    return execute


def _decode_json(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            pass
    return value


def _error(stage, exc):
    return {'stage': stage, 'type': type(exc).__name__, 'message': str(exc)}


def _turn_status(turn):
    for status in ('interrupted', 'partial', 'failed', 'completed'):
        if turn.get(status):
            return status
    return 'incomplete'


def run_hermes(
    task_message: str,
    system_message: str,
    provider_config: Mapping[str, Any],
    task_id: str,
    tools: Sequence[ToolDefinition],
    *,
    session=None,
    conversation_history=None,
    stream=None,
) -> dict[str, Any]:
    """Run one Hermes turn in the caller's isolated Python process and Hermes home.

    Provider configuration uses AIAgent keywords such as model, provider, base_url,
    api_key and api_mode. An explicit enabled_toolsets list is extended with the
    task toolset. When omitted or None, Hermes discovers it through its registry
    alongside the default toolsets. Tools use OpenAI function schemas (the inner
    function object) and synchronous handlers returning JSON values. The returned
    turn fields describe Hermes' exit, while tool receipts describe business execution.
    """
    agent = None
    registered = []
    calls = {}
    cleanup = {'agent_closed': None, 'tools_released': True, 'errors': []}
    result = {'task_id': task_id, 'status': 'failed', 'turn': {}, 'tool_calls': [], 'cleanup': cleanup}
    agent_options = dict(provider_config)
    caller_tool_started = agent_options.pop('tool_start_callback', None)
    caller_tool_completed = agent_options.pop('tool_complete_callback', None)

    def tool_started(call_id, name, arguments):
        calls[call_id] = {'id': call_id, 'name': name, 'arguments': deepcopy(arguments)}
        if caller_tool_started is not None:
            caller_tool_started(call_id, name, arguments)

    def tool_completed(call_id, name, arguments, value):
        calls.setdefault(call_id, {'id': call_id, 'name': name, 'arguments': deepcopy(arguments)})['result'] = (
            _decode_json(value)
        )
        if caller_tool_completed is not None:
            caller_tool_completed(call_id, name, arguments, value)

    with _REGISTRY_LOCK:
        stage = 'import'
        try:
            factory, registry = _load_hermes()
            stage = 'register_tools'
            for tool in tools:
                schema = deepcopy(tool['schema'])
                name = schema['name']
                if registry.get_entry(name) is not None:
                    raise ValueError(f'Hermes tool already registered: {name}')
                registry.register(name=name, toolset=_TOOLSET, schema=schema, handler=_json_handler(tool['handler']))
                registered.append(name)

            stage = 'start'
            enabled_toolsets = agent_options.get('enabled_toolsets')
            if registered and enabled_toolsets is not None and _TOOLSET not in enabled_toolsets:
                agent_options['enabled_toolsets'] = [*enabled_toolsets, _TOOLSET]
            if session is not None:
                persistence, session_id = session
                agent_options.update(persistence=persistence, session_id=session_id)
            agent = factory(
                **agent_options,
                tool_start_callback=tool_started,
                tool_complete_callback=tool_completed,
            )
            stage = 'turn'
            turn_options = {}
            if stream is not None:
                if not stream.attach(agent):
                    result['status'] = 'interrupted'
                    return result
                turn_options['stream_callback'] = stream.delta
            if session is not None:
                # Keep a stable active transcript for the application's durable per-turn checkpoint.
                agent.compression_enabled = False
                agent._micro_compact_enabled = False
                turn_options['conversation_history'] = conversation_history
            turn = agent.run_conversation(task_message, system_message=system_message, task_id=task_id,
                                          **turn_options)
            result['turn'] = {key: turn[key] for key in _TURN_FIELDS if key in turn}
            result['status'] = _turn_status(turn)

            # The transcript adds refusals and original arguments. Completion
            # callbacks retain results that context compression can replace.
            historical_ids = {call['id'] for message in conversation_history or []
                              for call in message.get('tool_calls') or []}
            for message in turn.get('messages', []):
                if message.get('role') == 'assistant':
                    for call in message.get('tool_calls') or []:
                        if call['id'] in historical_ids and call['id'] not in calls:
                            continue
                        function = call['function']
                        record = calls.setdefault(call['id'], {'id': call['id'], 'name': function['name']})
                        record['arguments'] = _decode_json(function.get('arguments'))
                if message.get('role') == 'tool' and message.get('tool_call_id') in calls:
                    record = calls[message['tool_call_id']]
                    if 'result' not in record:
                        record['result'] = _decode_json(message.get('content'))
        except Exception as exc:
            result['status'] = 'failed'
            result['error'] = _error(stage, exc)
        finally:
            if stream is not None:
                stream.detach()
            if agent is not None:
                try:
                    agent.close()
                    cleanup['agent_closed'] = True
                except Exception as exc:
                    cleanup['agent_closed'] = False
                    cleanup['errors'].append(_error('close', exc))
            for name in reversed(registered):
                try:
                    registry.deregister(name)
                except Exception as exc:
                    cleanup['tools_released'] = False
                    cleanup['errors'].append(_error(f'deregister:{name}', exc))

    result['tool_calls'] = list(calls.values())
    return result
