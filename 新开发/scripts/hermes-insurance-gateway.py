"""Launch the dedicated local insurance profile with the verified Hermes build."""

import argparse
import hashlib
import ipaddress
import os
from pathlib import Path
import runpy
import sys
from urllib.parse import urlsplit


PINNED_FILES = {
    'gateway/platforms/api_server_runs.py': '8489ae78510cc50603c2e018c6ce00e56d9f5e81daab4afa5a492489dfcb1602',
    'gateway/platforms/api_server_authority_runs.py': 'eb09b1011828987855ac192940ef0797aa64ab44b5627df9775717c8e0c439c5',
    'gateway/session_api_turn.py': '463e252579b053fb9f02bb201986d502fb9c0bf432faac609ae31852aa67d034',
    'gateway/session_ingress.py': '060e9b3a65c876f1a3d4a10c3d2e4fea9251348611530bf60eebec1174ffa732',
    'hermes_cli/plugins_context.py': '949705a3b4157c30a2fd4eb952f3f1c741d182b85d2c8e8097af354688cc10e9',
    'hermes_cli/middleware.py': '1fe2e27888aab268f5938b3efc33cb70cd137443c6dea1587c37bdb370b66a2d',
    'model_tools.py': '49c91ba31bcaea00732c58387b307e09aaf7e5057f428ae2eca443b93e14d7a7',
}
PLUGIN_ID = 'baoxian-insurance'
MANIFEST = f'name: {PLUGIN_ID}\nversion: 1.0.0\ndescription: Read-only insurance products and evidence\n'
ENTRY = 'from baoxian_api.agent_runtime.insurance_plugin import register\n'


def _install(profile):
    from ruamel.yaml import YAML
    from hermes_cli.default_soul import DEFAULT_SOUL_MD, is_legacy_template_soul

    config = YAML(typ='safe').load((profile / 'config.yaml').read_text(encoding='utf-8'))
    memory = config.get('memory', {})
    auxiliary = config.get('auxiliary', {})
    if (config.get('platform_toolsets', {}).get('api_server') != ['insurance_read']
            or config.get('plugins', {}).get('enabled') != [PLUGIN_ID]
            or config.get('tools', {}).get('tool_search', {}).get('enabled') != 'off'
            or any(memory.get(key) is not False for key in ('memory_enabled', 'user_profile_enabled'))
            or any(auxiliary.get(section, {}).get('enabled') is not False
                   for section in ('background_review', 'title_generation'))):
        raise SystemExit('Insurance Gateway requires the dedicated config described in 保险Agent对话HTTP契约.md')
    soul = profile / 'SOUL.md'
    current_soul = soul.read_text(encoding='utf-8-sig') if soul.exists() else None
    if (current_soul is None or current_soul.strip() == DEFAULT_SOUL_MD.strip()
            or is_legacy_template_soul(current_soul)):
        template = Path(__file__).resolve().parents[1] / 'config/hermes-insurance/SOUL.md'
        soul.write_text(template.read_text(encoding='utf-8'), encoding='utf-8')
    plugin = profile / 'plugins' / PLUGIN_ID
    plugin.mkdir(parents=True, exist_ok=True)
    for name, content in [('plugin.yaml', MANIFEST), ('__init__.py', ENTRY)]:
        path = plugin / name
        try:
            with path.open('x', encoding='utf-8') as file:
                file.write(content)
        except FileExistsError:
            if path.read_text(encoding='utf-8') != content:
                raise SystemExit(f'Unexpected existing plugin file: {path}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True, help='Hermes 04be1bc06ba9fb3a7326679b0036bb65daaeda85')
    parser.add_argument('--tenant', help='tenant entry in INSURANCE_HERMES_PROFILES')
    args = parser.parse_args()
    source = args.source.resolve()
    for path, digest in PINNED_FILES.items():
        if hashlib.sha256((source / path).read_bytes()).hexdigest() != digest:
            raise SystemExit(f'Hermes source differs from the pinned build at {path}')
    sys.path[:0] = [str(source), str(Path(__file__).resolve().parents[1] / 'apps/backend-python')]
    from baoxian_api.insurance_gateway import GatewayReceipts

    port = os.environ.get('API_SERVER_PORT', '8642')
    runtime_id = None
    if args.tenant:
        from baoxian_api.insurance_profiles import load_profiles

        profiles = load_profiles(os.environ['INSURANCE_HERMES_PROFILES'],
                                 legacy_directory=os.environ.get('INSURANCE_CONVERSATION_DIR'),
                                 legacy_gateway_url=os.environ.get('INSURANCE_GATEWAY_URL'))
        if args.tenant not in profiles:
            parser.error('tenant is missing from INSURANCE_HERMES_PROFILES')
        runtime = profiles[args.tenant]
        directory, profile, key = runtime.directory, runtime.home, runtime.gateway_key(os.environ)
        address = urlsplit(runtime.gateway_url)
        host, port = address.hostname, str(address.port)
        runtime_id = runtime.runtime_id
        os.environ.update(BAOXIAN_GATEWAY_TENANT=args.tenant, BAOXIAN_GATEWAY_RUNTIME=runtime_id)
    else:
        directory = Path(os.environ['INSURANCE_CONVERSATION_DIR']).expanduser().resolve()
        profile = directory / 'hermes-home'
        key = os.environ['INSURANCE_GATEWAY_API_KEY']
        host = os.environ.get('API_SERVER_HOST', '127.0.0.1')
        os.environ.pop('BAOXIAN_GATEWAY_TENANT', None)
        os.environ.pop('BAOXIAN_GATEWAY_RUNTIME', None)
    if host == 'localhost':
        host = '127.0.0.1'
    if not ipaddress.ip_address(host).is_loopback or not key or not all(33 <= ord(c) <= 126 for c in key):
        raise SystemExit('Insurance Gateway requires a loopback IP and a visible ASCII API key')
    GatewayReceipts(directory, tenant_id=args.tenant, runtime_id=runtime_id)
    _install(profile)
    os.environ.update(
        INSURANCE_CONVERSATION_DIR=str(directory),
        HERMES_HOME=str(profile), API_SERVER_HOST=host, API_SERVER_ENABLED='true', API_SERVER_KEY=key,
        API_SERVER_PORT=port,
        BAOXIAN_ENABLE_INSURANCE_GATEWAY_PLUGIN='1', HERMES_DISABLE_LAZY_INSTALLS='1',
    )
    sys.argv = ['hermes', 'gateway', 'run', '--no-supervise']
    runpy.run_module('hermes_cli.main', run_name='__main__')


if __name__ == '__main__':
    main()
