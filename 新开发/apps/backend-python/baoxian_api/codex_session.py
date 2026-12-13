"""A scoped tool session driven by an external Codex process. No model or provider here."""
import json
import sys
from time import monotonic


def run_external(message, instructions, config, task_id, tools):
    """Execute explicit JSON calls or a duplex JSON-lines dialogue. Never infer a next action."""
    mode = config.get('transport')
    if mode not in ('stdio', 'plan'):
        raise ValueError('external_codex_session_required')
    plan = config.get('calls')
    if mode == 'plan' and (not isinstance(plan, list) or not plan):
        raise ValueError('external_calls_required')
    handlers = {t['schema']['name']: t['handler'] for t in tools}
    if len(handlers) != len(tools):
        raise ValueError('duplicate_tool')
    calls = []
    started = monotonic()

    def emit(value):
        print(json.dumps(value, ensure_ascii=False, allow_nan=False), flush=True)

    def receive():
        if mode == 'plan':
            yield from plan
        else:
            emit(dict(task_id=task_id, message=message, instructions=instructions,
                      tools=[t['schema'] for t in tools]))
            for line in sys.stdin:
                yield json.loads(line)

    def resolve(value):
        if isinstance(value, dict):
            if value.keys() == {'$result'}:
                index, field = value['$result']
                if type(index) is not int or not 0 <= index < len(calls):
                    raise ValueError('invalid_result_reference')
                return calls[index]['result'][field]
            return {k:resolve(v) for k,v in value.items()}
        return [resolve(v) for v in value] if isinstance(value,list) else value

    status, reason = 'incomplete', 'missing_finish'
    for action in receive():
        if not isinstance(action, dict):
            raise ValueError('invalid_external_action')
        if monotonic() - started >= config.get('run_budget_seconds', float('inf')):
            reason = 'wall_clock_budget_exhausted'
            break
        if action == {'finish': True}:
            if mode == 'plan' and len(calls) + 1 != len(plan):
                raise ValueError('actions_after_finish')
            if calls:
                status, reason = 'completed', 'external_finish'
            break
        if len(calls) >= config.get('max_iterations', float('inf')):
            reason = 'max_iterations_reached'
            break
        name, arguments = action.get('name'), action.get('arguments', {})
        if (set(action) - {'name', 'arguments'} or name not in handlers or not isinstance(arguments, dict)):
            raise ValueError('unknown_external_action')
        arguments = resolve(arguments)
        result = handlers[name](arguments)
        call = dict(name=name, arguments=arguments, result=result)
        calls.append(call)
        if mode == 'stdio':
            emit(call)
        elif isinstance(result, dict) and (result.get('error') or result.get('status') in ('failed', 'cancelled')):
            status, reason = 'failed', 'tool_failed'
            break
    return dict(task_id=task_id, transport=mode, status=status,
                turn={'turn_exit_reason': reason}, tool_calls=calls)


def session_options(plan):
    if plan is None:
        return {'transport': 'stdio'}
    return {'transport': 'plan', 'calls': json.loads(plan.read_text(encoding='utf-8-sig'))}
