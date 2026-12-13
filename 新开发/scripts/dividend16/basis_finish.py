"""Record the fixed and adjustable service modes after release acceptance."""
import sys,json,hashlib,httpx
from pathlib import Path
from collections import Counter
from rate_basis import DEV,OUT,CUT,read
from basis_report import report

def finish(name):
    root=CUT/name
    d=CUT/('checks-'+name)
    pin=read(d/'pin.json')
    assert read(CUT/'active.json')==pin
    assert read(d/'accepted.json')==read(CUT/('accepted-'+pin['sha256']))
    assert read(d/'http-3001.json')==read(d/'http-18716.json')
    stage=read(DEV/f'.runtime/accumulation-20261213/form-{name}-18719.json')
    live=read(DEV/f'.runtime/accumulation-20261213/form-{name}-5173.json')
    assert len(stage)==len(live)==27
    for i,result in live.items():assert result==stage[i][:len(result)],i
    basis=read(root/'app/annual_rates.json')
    assert basis==read(OUT/'annual_rates.json')
    evidence=read(OUT/'evidence.json')
    modes={}
    rejected=[]
    with httpx.Client(base_url='http://127.0.0.1:5173',timeout=180,trust_env=False)as c:
        assert c.get('/health').raise_for_status().json()['edition']==pin['sha256']
        assert len(c.get('/data/catalog.json').raise_for_status().json())==47
        for pid,row in evidence.items():
            resp=c.get(f'/api/trial/{pid}/options').raise_for_status()
            assert resp.headers['x-product-edition']==pin['sha256']
            m=next((x for x in resp.json()['dividendPolicy']['methods'] if x['id']=='accumulate'),None)
            if not m:
                assert row['rateMode']=='unsupported'
                modes[pid]='unsupported'
            else:
                assert row['rateMode']==m['rateMode'] and row['rate']==m.get('rate')
                assert pid in live
                modes[pid]=m['rateMode']
            if pid in ('16','510','528','542','554','164'):
                q=read(root/f'data/{pid}.json')['scenarios'][0]['trialInputs']
                q.update(dividend_option='accumulate',accumulation_rate=3.5)
                assert c.post(f'/api/trial/{pid}',json=q).status_code==422
                rejected.append(pid)
    counts=Counter(modes.values())
    assert counts==dict(disclosed=11,implied=8,assumption=8,unsupported=5)
    result=dict(edition=pin,modes=modes,counts=counts,rejected_conflicting_or_unsupported=rejected,
                trial_count=sum(len(z) for z in live.values()),form_product_count=len(live))
    (d/'rate-readback.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
    report(name)
    docs=DEV/'docs/0.项目整体'
    p=docs/'本机生产切换.md'
    s=p.read_text(encoding='utf8')
    h='## '+name+' 累积生息资格和利率基准'
    if h not in s:
        title,rest=s.split('\n',1)
        p.write_text(title+'\n\n'+h+f"""

本机 5173 已使用 {name}。47 款中 32 款为分红险，27 款提供累积生息，其中明示基准 11 款，推算基准 8 款，允许选择 8 款。#16 保留现金领取和抵付，不以储存推定计息。原有 33 款候选仍在 8733。逐款查看[资格与利率依据](分红险累积生息资格与基准利率-20261213.md)。

[开放回执](../../.runtime/codex-cutover-20261212/checks-{name}/accepted.json) · [正式页面和利率复查](../../.runtime/codex-cutover-20261212/checks-{name}/rate-readback.json) · [回退指针](../../.runtime/codex-cutover-20261212/checks-{name}/prior/active.json)

封装 SHA-256 为 `{pin['sha256']}`。历史记录中曾将 16 号储存选项作为累息试算，此口径已停用。
"""+rest,encoding='utf8')
    p=docs/'产品解析与演示清单-20261213.md'
    p.write_text(p.read_text(encoding='utf8').replace('本机 release-10 · 99 款','本机 '+name+' · 99 款'),encoding='utf8')
    for f in ['48款分红险红利累积利率披露盘点-20261213.md','红利累积生息试算与逐款检查-20261213.md']:
        p=docs/f
        s=p.read_text(encoding='utf8')
        if '分红险累积生息资格与基准利率-20261213.md' not in s:
            p.write_text('> 本文为历史版本的核查记录。#16 不支持累积生息，最新口径请查看[资格与利率依据](分红险累积生息资格与基准利率-20261213.md)。\n\n'+s,encoding='utf8')
    print(counts,'live trials',result['trial_count'])
if __name__=='__main__':finish(sys.argv[1])

