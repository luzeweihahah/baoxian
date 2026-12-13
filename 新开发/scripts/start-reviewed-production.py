"""Local production entry point. Never load database, crawl, bucket or management credentials."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from hashlib import sha256
import time
import socket

import httpx
from dotenv import dotenv_values

dev=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(dev/'apps/backend-python'))
from baoxian_api.hermes_isolated_profile import render_isolated_config_yaml, build_isolated_hermes_env

runtime=dev/'.runtime'
state=runtime/'codex-cutover-20261212'
private=state/'private'
home=private/'hermes'
pin=json.loads((state/'active.json').read_bytes())
version=pin['sha256']
release=(state/pin['release']).resolve()
seal=(release/'seal.json').read_bytes()
if release.parent!=state or sha256(seal).hexdigest()!=version:
    raise SystemExit('bad release pin')
# The web process verifies every file before using product data. Check the bootstrap
# modules and separate stdio entry here, before any edition-specific code executes.
files=json.loads(seal)
for file in ('app/published_server.py','app/published_chat.py','app/local_delivery.py','app/published_mcp.py'):
    if sha256((release/file).read_bytes()).hexdigest()!=files[file]:
        raise SystemExit('unsealed file '+file)
keys=private/'keys.json'
if not keys.exists():
    with keys.open('x') as f:
        json.dump({k:secrets.token_urlsafe(48) for k in ('gateway','reader')},f)
auth=json.loads(keys.read_bytes())
safe={k:v for k,v in os.environ.items() if k.upper() in {
    'PATH','SYSTEMROOT','WINDIR','COMSPEC','PATHEXT','USERPROFILE','HOMEPATH','HOMEDRIVE',
    'TMP','TEMP','USERNAME','APPDATA','LOCALAPPDATA','PROGRAMDATA','PROGRAMFILES','PROGRAMFILES(X86)',
    'SYSTEMDRIVE','PROCESSOR_ARCHITECTURE','NUMBER_OF_PROCESSORS','HERMES_GIT_BASH_PATH'}}
safe.update(PYTHONUTF8='1',PYTHONDONTWRITEBYTECODE='1',NO_PROXY='localhost,127.0.0.1')
home.mkdir(exist_ok=True)
mcp=release/'app/published_mcp.py'
model=dotenv_values(dev/'.env',interpolate=False)
yaml=render_isolated_config_yaml(python_executable=str(runtime/'insurance-mcp-venv/Scripts/python.exe'),
    mcp_base_url='http://127.0.0.1:3001',mcp_client_token=auth['reader'],
    model_default=model['DEEPSEEK_MODEL'],model_provider='deepseek',model_base_url=model['DEEPSEEK_BASE_URL'])
yaml=yaml.replace("['-m', 'baoxian_api.insurance_mcp']",json.dumps(['-B','-X','utf8',str(mcp)]))
yaml+=f'      PUBLISHED_EDITION: "{version}"\n'
(home/'config.yaml').write_text(yaml,encoding='utf-8')
(home/'SOUL.md').write_text("""你使用已发布的本地产品资料解答保险咨询。只能通过 baoxian 只读工具搜索产品、取同版原件和公式证据、报价、查单年现价、分页演示及查询与核算已登记给付。先查给付组和所需事实，默认严格核算，未绑定不计算。公式目录按 next_offset 翻页，按 formula_id 查原文。先查产品与条件，按原件、年度和实际适用情景回答。金额缺失、条件不支持、保证状态不完整、预览及红利曲线估算必须明确说明。禁止自行补数、跨产品套用、调用采集和写入。不要把情景值说成保证收益。""",encoding='utf-8')
source=runtime/'hermes-04be1bc'
venv=runtime/'production-gateway-314'
py=venv/'Scripts/python.exe'
gateway_env=build_isolated_hermes_env(safe,hermes_home=home,api_port=8642,api_key=auth['gateway'])
gateway_env.update(HERMES_GATEWAY_LOCK_DIR=str(private/'gateway-locks'),
                   PYTHONPATH=os.pathsep.join([str(source),str(venv/'Lib/site-packages')]),
                   DEEPSEEK_API_KEY=os.environ.get('DEEPSEEK_API_KEY',''))
services={
    'web': ([sys.executable,'-B','-X','utf8',str(release/'app/published_server.py'),version,'3001','5173'],
            dict(safe,PUBLISHED_CLIENT_TOKEN=auth['reader'],REVIEW_GATEWAY_KEY=auth['gateway'],
                 REVIEW_GATEWAY_URL='http://127.0.0.1:8642', REVIEW_CHAT_DIR=str(private/'web-conversations')),[3001,5173]),
    'gateway': ([str(py),'-B','-X','utf8','-m','hermes_cli.main','gateway','run','--no-supervise'],
                gateway_env,[8642])}
for name,(argv,environment,ports) in services.items():
    if sys.argv[1:] and name not in sys.argv[1:]:
        continue
    if name=='gateway':
        subprocess.run([str(py),'-B','-c',
            'import sys; assert sys.version_info[:2] == (3,14); import tools.mcp_oauth'],
            env=gateway_env,cwd=private,check=True,creationflags=subprocess.CREATE_NO_WINDOW)
    for port in ports:
        with socket.socket() as probe:
            probe.bind(('127.0.0.1',port))
    with (private/f'{name}.log').open('ab') as log:
        proc=subprocess.Popen(argv,cwd=private,env=environment,stdin=subprocess.DEVNULL,
            stdout=log,stderr=log,creationflags=subprocess.CREATE_NO_WINDOW)
    (private/f'{name}.pid').write_text(str(proc.pid))
    for _ in range(240):
        if proc.poll() is not None:
            raise SystemExit(f'{name} exited {proc.returncode}')
        try:
            with httpx.Client(trust_env=False,timeout=3) as client:
                for port in ports:
                    url=f'http://127.0.0.1:{port}/health'
                    res=client.get(url).raise_for_status().json()
                    if res['status']!='ok' or (name=='web' and res['edition']!=version):
                        raise ValueError('wrong process')
            print(name,proc.pid,ports,'ok',flush=True)
            break
        except httpx.HTTPError:
            time.sleep(0.5)
    else:
        raise SystemExit(name+' startup timeout')
