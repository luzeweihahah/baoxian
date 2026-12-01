import os

import uvicorn


def serve(env):
    host = env.get('API_HOST', '').strip() or '127.0.0.1'
    if (env.get('INSURANCE_CONVERSATION_DIR', '').strip()
            and (env.get('ILLUSTRATION_PROVIDER_CONFIG') or env.get('INSURANCE_GATEWAY_URL'))
            and host not in ('127.0.0.1', '::1', 'localhost')):
        raise ValueError('保险对话服务仅支持本机回环地址')
    uvicorn.run('baoxian_api.main:create_application', factory=True,
                host=host,
                port=int(env.get('API_PORT', '').strip() or '3001'))


if __name__ == '__main__':
    serve(os.environ)
