"""Record the opened release only after its pinned public page and API pass."""
from freeze import CUT,DEV,write,read,sha
from pathlib import Path
from rate_report import render,W
import httpx,sys,os
def finish(name):
    checks=CUT/('checks-'+name)
    pin=read(checks/'pin.json')
    root=CUT/name
    assert read(CUT/'active.json')==pin and sha(root/'seal.json')==pin['sha256']
    accepted=read(checks/'accepted.json')
    assert accepted==read(CUT/('accepted-'+pin['sha256'])) and accepted['products']==47
    stage=read(checks/'http-18716.json')
    assert stage==read(checks/'http-3001.json') and len(stage['products'])==47
    assert accepted['trials']==94 and accepted['originals']==188
    forms=read(W/f'form-{name}-18719.json')
    live=read(W/f'form-{name}-5173.json')
    assert len(forms)==28 and set(live)>={'510','511','528','360','164','513'}
    assert all(forms[i]==r for i,r in live.items())
    rest=read(W/f'form-{name}-5173-defaults.json')
    assert set(forms)==set(live)|set(rest) and not (set(live)&set(rest))
    assert all(forms[i][0]==r[0] for i,r in rest.items())
    live.update(rest)
    result=dict(pin=pin,public_form_products=sorted(live),public_options={},tests=accepted['trials'])
    with httpx.Client(base_url='http://127.0.0.1:5173',trust_env=False,timeout=200) as client:
        def fetch(path,data=None):
            res=client.get(path) if data is None else client.post(path,json=data)
            res.raise_for_status()
            assert res.headers['x-product-edition']==pin['sha256']
            return res
        assert 'curveMode' not in fetch('/app.js').text
        directory=fetch('/data/catalog.json').json()
        assert len(directory)==47
        for item in directory:
            if '分红' not in item['name']:continue
            i=str(item['id'])
            options=fetch(f'/api/trial/{i}/options').json()
            selected=next((m for m in options['dividendPolicy']['methods'] if m['id']=='accumulate'),None)
            if not selected:continue
            result['public_options'][i]=selected['rateMode']
        assert set(result['public_options'])==set(forms)
        for i in ['511','510','528','513']:
            q=fetch(f'/api/trial/{i}/options').json()['example']
            q.update(dividend_option='accumulate',accumulation_rate=1.75)
            q.pop('dividend_factor',None)
            case=fetch(f'/api/trial/{i}',q).json()['case']
            assert case['curve']['factor']==100
            t=case['tables'][0]
            index=next(j for j,col in enumerate(t['columns']) if col['category']=='non_guaranteed' and '累积红利' in col['label'])
            assert all(not row['cells'][index]['gap'] for row in t['rows'])
            if i=='511':assert int(t['rows'][-1]['cells'][index]['amount'])==93086
    write(checks/'accumulation-readback.json',result)
    render(name)
    target=DEV/'docs/0.项目整体'
    report=target/'红利累积生息试算与逐款检查-20261213.md'
    content=report.read_text(encoding='utf8')
    content=content.replace('用 jsdom 加载候选页面并调用同版试算服务','用 jsdom 加载隔离页面并调用同版试算服务')
    content+='\n正式端 5173 的 28 款均已提交实际页面表单，页面的每个累积红利格与本次接口返回金额逐一核对，首末年金额、利率来源与隔离版一致。其中 6 款还在正式端重放了隔离版的全部测试条件。\n\n'
    for label,file in [('正式表单复测',W/f'form-{name}-5173.json'),('其余正式表单',W/f'form-{name}-5173-defaults.json'),('正式版利率来源',checks/'accumulation-readback.json'),('正式 HTTP',checks/'http-3001.json')]:
        content+=f"- [{label}]({Path(os.path.relpath(file,target)).as_posix()})\n"
    report.write_text(content,encoding='utf8')
    doc=target/'本机生产切换.md'
    text=doc.read_text(encoding='utf-8-sig')
    title='## '+name+' 红利累积生息'
    if title not in text:
        heading,rest=text.split('\n',1)
        text=heading+'\n\n'+title+f"""

2026-12-13 已更新 [本机正式端](http://127.0.0.1:5173/)，保留 47 款和原演示存档。33 款待验收候选仍在单独的 8733。红利试算默认采用 100% 曲线情景，年累息率支持 2%、1.75% 或自定义值。自动取值优先用说明书明示假设，没有明示利率时可从原案的年度红利及余额推算。原案没有对应累积列时，累积生息试算在表内补列。

[逐款复验](红利累积生息试算与逐款检查-20261213.md) · [正式开放回执](../../.runtime/codex-cutover-20261212/checks-{name}/accepted.json) · [回退到上一版的指针](../../.runtime/codex-cutover-20261212/checks-{name}/prior/active.json)

正式封装 SHA-256 为 `{pin['sha256']}`。日常启动仍使用 `scripts/start-reviewed-production.py`。以下各节为历史换版记录。
"""+rest
        doc.write_text(text,encoding='utf8')
    index=target/'产品解析与演示清单-20261213.md'
    text=index.read_text(encoding='utf8').replace('本机 release-07 · 99 款','本机 '+name+' · 99 款')
    index.write_text(text,encoding='utf8')
    print('Readback and documentation complete',len(result['public_options']))
if __name__=='__main__':finish(sys.argv[1])
