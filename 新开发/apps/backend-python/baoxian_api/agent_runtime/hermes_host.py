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
) -> dict[str, Any]:
    """Run one Hermes turn in the caller's isolated Python process and Hermes home.

    Provider configuration uses AIAgent keywords such as model, provider, base_url,
    api_key and api_mode. Tools use OpenAI function schemas (the inner function
    object) and synchronous handlers returning JSON values. The returned turn
    fields describe Hermes' exit, while tool receipts describe business execution.
    """
    agent = None
    registered = []
    calls = {}
    cleanup = {'agent_closed': None, 'tools_released': True, 'errors': []}
    result = {'task_id': task_id, 'status': 'failed', 'turn': {}, 'tool_calls': [], 'cleanup': cleanup}

    def tool_started(call_id, name, arguments):
        calls[call_id] = {'id': call_id, 'name': name, 'arguments': deepcopy(arguments)}

    def tool_completed(call_id, name, arguments, value):
        calls.setdefault(call_id, {'id': call_id, 'name': name, 'arguments': deepcopy(arguments)})['result'] = (
            _decode_json(value)
        )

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
            agent = factory(
                **provider_config,
                enabled_toolsets=[_TOOLSET] if registered else [],
                tool_start_callback=tool_started,
                tool_complete_callback=tool_completed,
                quiet_mode=True,
                skip_context_files=True,
                skip_memory=True,
                skip_background_review=True,
                save_trajectories=False,
            )
            stage = 'turn'
            turn = agent.run_conversation(task_message, system_message=system_message, task_id=task_id)
            result['turn'] = {key: turn[key] for key in _TURN_FIELDS if key in turn}
            result['status'] = _turn_status(turn)

            # Reconcile callbacks with the transcript, which also contains tool
            # refusals and arguments before Hermes' display redaction.
            for message in turn.get('messages', []):
                if message.get('role') == 'assistant':
                    for call in message.get('tool_calls') or []:
                        function = call['function']
                        record = calls.setdefault(call['id'], {'id': call['id'], 'name': function['name']})
                        record['arguments'] = _decode_json(function.get('arguments'))
                if message.get('role') == 'tool' and message.get('tool_call_id') in calls:
                    calls[message['tool_call_id']]['result'] = _decode_json(message.get('content'))
        except Exception as exc:
            result['status'] = 'failed'
            result['error'] = _error(stage, exc)
        finally:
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
