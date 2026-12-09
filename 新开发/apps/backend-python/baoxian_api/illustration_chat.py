"""A Hermes turn shares the API's fixed product and source snapshot."""
import json
from pathlib import Path
from uuid import uuid4
from pydantic import BaseModel, Field
from .agent_runtime.hermes_host import run_hermes
from .illustration import Conditions
from .illustration_tools import CALCULATION_REPLY, calculation_definitions, calculation_inputs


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


def chat_from_env(env):
    load_config = provider_config_from_env(env)
    if load_config is None:
        return None

    def chat(product_id, rules, request, lookup):
        config = load_config()
        receipts = []
        def invoke(model, calculate, args):
            _, data = calculation_inputs(model, request.conditions.model_dump(), args)
            result, output = calculate(product_id, rules, data, lookup)
            receipts.append(result)
            return output

        prompt = json.dumps(dict(question=request.question, current=request.conditions.model_dump(mode='json')),
                            ensure_ascii=False)
        instructions = (
            '按本轮问题回答，使用用户给定的条件，缺少必要条件时补问。'
            '完整表由界面展示，可补充演示假设和用户关心的解读。'
            + CALCULATION_REPLY
        )
        turn = run_hermes(prompt, instructions, config, f'illustration-{uuid4().hex}',
                          calculation_definitions(invoke))
        return dict(message=turn['turn'].get('final_response') or '对话未完成，可手动选择条件。',
                    result=receipts[-1] if receipts else None)
    return chat
