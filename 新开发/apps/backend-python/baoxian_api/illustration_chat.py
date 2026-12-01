"""A Hermes turn shares the API's fixed product and source snapshot."""
import json
from pathlib import Path
from uuid import uuid4
from pydantic import BaseModel, Field
from .agent_runtime.hermes_host import run_hermes
from .illustration import Conditions, illustration


class ChatInput(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    conditions: Conditions = Field(default_factory=Conditions)


def provider_config_from_env(env):
    path = env.get('ILLUSTRATION_PROVIDER_CONFIG')
    if not path:
        return None

    def load():
        config = json.loads(Path(path).read_text(encoding='utf-8-sig'))
        if config.get('base_url', '').rstrip('/') in {'https://api.deepseek.com', 'https://api.deepseek.com/v1'} and env.get('DEEPSEEK_API_KEY'):
            config['api_key'] = env['DEEPSEEK_API_KEY']
        config.update(enabled_toolsets=[], skip_context_files=True, skip_memory=True, quiet_mode=True)
        return config
    return load


def summarize_illustration(result):
    rows = result['rows']
    first_payment = next((row for row in rows if row.get('events')), None)
    return {key: value for key, value in result.items() if key != 'rows'} | {
        'year_count': len(rows), 'first_payment': first_payment,
        'first_year': rows[0] if rows else None, 'last_year': rows[-1] if rows else None}


def chat_from_env(env):
    load_config = provider_config_from_env(env)
    if load_config is None:
        return None

    def chat(product_id, rules, request, lookup):
        config = load_config()
        receipts = []
        def calculate(args):
            conditions = Conditions.model_validate({**request.conditions.model_dump(), **args})
            receipts.append(illustration(product_id, rules, conditions, lookup))
            return summarize_illustration(receipts[-1])
        schema = dict(name='illustrate_product', description='按已选产品条件查询年度演示及可选表。', parameters=Conditions.model_json_schema())
        prompt = json.dumps(dict(question=request.question, current=request.conditions.model_dump(mode='json'),
                                 available=illustration(product_id, rules, Conditions(), lookup)['table_keys']), ensure_ascii=False)
        instructions = (
            '仅使用用户给定的被保险人条件。调用 illustrate_product 并按回执补问。'
            '引用回执的现价金额并说明是外部拟合近似。解释现价换算时，按 source.cash_value_basis '
            '使用原模型格值 × amount ÷ table_unit_amount，input 指定年交保费或基本保险金额。'
            '费率换算是另一项计算，rate_source 只用于解释保费和保额的换算。'
            '引用试算金额的绝对容差时使用对应行的 absolute_tolerance。'
            '已验证的投保年龄以所选表回执的 ages 为准。尚未确定表时，只询问用户投保年龄。'
            '将保障结束年龄单独叙述。'
        )
        turn = run_hermes(prompt, instructions, config, f'illustration-{uuid4().hex}',
                          [dict(schema=schema, handler=calculate)])
        return dict(message=turn['turn'].get('final_response') or '对话未完成，可手动选择条件。',
                    result=receipts[-1] if receipts else None)
    return chat
