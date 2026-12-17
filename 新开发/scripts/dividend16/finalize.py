"""Publish local readback links only after all services and public form tests pass."""
from report import report
from freeze import *
import sys,httpx
def finish(name):
    checks=CUT/('checks-'+name)
    pin=read(checks/'pin.json')
    assert read(CUT/'active.json')==pin
    for port in (5173,3001):
        with httpx.Client(base_url=f'http://127.0.0.1:{port}',trust_env=False,timeout=45) as c:
            assert c.get('/health').raise_for_status().json()['edition']==pin['sha256']
            catalog=c.get('/data/catalog.json').raise_for_status().json()
            assert len(catalog)==47 and not {266,267}&{v['id'] for v in catalog}
            assert c.get('/api/products').status_code==401
            assert c.get('/api/trial/266/options').status_code==404
    report(name)
    doc=DEV/'docs/0.项目整体/本机生产切换.md'
    original=doc.read_text(encoding='utf-8-sig')
    title='# 本机生产切换'
    if '## '+name+' 分红险扩展' not in original:
        assert original.startswith(title)
        intro=f"""
## {name} 分红险扩展

2026-12-13 正式版已开放 [47 款演示](http://127.0.0.1:5173/)。本次新增 16 款，来自独立验收的 49 款协会资料。#266、#267 按最新确认仍为待接入。见 [产品清单](产品解析与演示清单-20261213.md) 和 [逐款验收](分红险16款接入与逐款验收-20261213.md)。

活动封装 `{pin['sha256']}` 保留 release-04 的 31 款原登记，扩展部分通过只读适配器加载。同版原件、费率终稿、现价、正文、附注和产品规则按封装固定。原有封装和旧库未改。

[正式开放回执](../../.runtime/codex-cutover-20261212/checks-{name}/accepted.json) · [回退指针](../../.runtime/codex-cutover-20261212/checks-{name}/prior/active.json) · [查验步骤](../../scripts/dividend16/README.md)

日常重启仍用 `scripts/start-reviewed-production.py`，勿重建历史封装。发布过渡版本未开放，回退目标为 release-04。

## 上一版记录
"""
        doc.write_text(title+'\n'+intro+original[len(title):],encoding='utf8')
    ref=DEV/'skills/insurance-illustration/references/test-record.md'
    text=ref.read_text(encoding='utf8')
    if '协会 16 款的正式接入' not in text:
        text+=f"""
## 协会 16 款的正式接入

2026-12-13 的 {name} 为本机 47 款封装。先用正式端盘点命令核对当前活动版本。协会 16 款的试算经 `app/dividend16/bridge.py` 消费本版登记及 `materials/`。不要套用 50 款 worker 的默认批次和旧版快照。太平乐享一生的本机演示编号为 {public(UUID)}，原 UUID 仍保存在登记中。

按 [查验步骤](../../../scripts/dividend16/README.md) 核对原件、回执、公式和实际端点。[逐款验收报告](../../../docs/0.项目整体/分红险16款接入与逐款验收-20261213.md) 记录缺率、月领现价、增额再分红及披露精度限制。#266 和 #267 继续按待接入处理。
"""
        ref.write_text(text,encoding='utf8')
    old=DEV/'.runtime/产品解析与演示接入清单-20261212.md'
    t=old.read_text(encoding='utf8')
    if '20261213.md' not in t:
        old.write_text('> 这是 2026-12-12 的历史盘点。请看 [当前清单](../docs/0.项目整体/产品解析与演示清单-20261213.md)。\n\n'+t,encoding='utf8')
if __name__=='__main__':finish(sys.argv[1])

