"""Build the isolated review catalog and two real archives without copying the old edition."""
import gzip
import json
import shutil
import sys
from reference266 import DEV, SOURCE, WORK, PID, Reference, digest, read, save, SAMPLES

sys.path.insert(0, str(DEV/'apps/illustration-review'))
from intake_preview import APP, CUTOVER, Preview

FILES = WORK/'preview'


def request(key, amount=200000):
    sex, age, pay, end = key
    fields = dict(sex=sex, age=age, payment_mode='annual' if pay else 'single',
                  basic_amount=str(amount), scenario_axes=dict(coverage_to_age=end))
    if pay:
        fields['payment_years'] = pay
    return fields


def display(ref, reg):
    keys = set()
    for t in reg['tables']:
        assert [c['label'] for c in t['columns']] == ref.headers[SAMPLES[0]]
        keys.add((t['columns'][2]['column_key'], t['columns'][3]['column_key']))
    (premium,cumulative), = keys
    return dict(premium=premium,cumulative=cumulative,
                scope='按附加险本身的正常责任演示，保费和现金价值只含本附加险。到达年龄按年初计算。重疾与身故分别演示，符合特定疾病条件时才额外给付。说明书两案省略了第 11 至 17 年，本表按同版费率和现价逐年计算。')


def make():
    ref = Reference()
    source = WORK / f'published/{PID}.json.gz'
    bundle = json.loads(gzip.decompress(source.read_bytes()))
    reg = bundle['snapshot']['full_illustration_registration']['registration']
    docs = []
    (FILES/'originals').mkdir(exist_ok=True,parents=True)
    for kind in ('prospectus','clause','rate_table','cash_value_table'):
        info=ref.docs[kind]
        doc=SOURCE/info['pdf']
        dest=FILES/f"originals/{info['id']}.pdf"
        if not dest.is_file() or digest(dest)!=info['sha256']:
            shutil.copyfile(doc,dest)
        docs.append(dict(id=info['id'],name=doc.name,type=kind,sha=info['sha256'],available=True))
    pin=read(CUTOVER/'active.json')
    meta=dict(id=PID,company=ref.product['company'],name=ref.product['name'],cases=len(SAMPLES),
              current=True,refreshed=True,partial=False,note='附加险独立演示，含保至 25 岁和 30 岁两案。')
    save(FILES/'intake.json',dict(base=pin,product=PID,entry=meta,snapshot_sha256=digest(source),
                                  documents=docs,**display(ref,reg)))
    preview=Preview(WORK)
    assert preview.search('小魁星')==[meta] and preview.search('266')==[meta]
    assert PID not in {item['id'] for item in read(preview.base/'data/catalog.json')}
    cases=[]
    for index,key in enumerate(SAMPLES,1):
        fields=request(key)
        result=preview.run_trial(PID,fields)
        case=result['case']
        if not case['tables'] or not case['tables'][0]['rows'] or case['tables'][0]['missing']:
            raise ValueError((key,result.get('missing'),result.get('issue')))
        case.update(trialInputs=fields,archive=f'266-case-{index}')
        cases.append(case)
    save(preview.item_path(PID),dict(**meta,documents=docs,scenarios=cases))
    save(FILES/'data/catalog.json',preview.catalog)
    page=(APP/'index.html').read_text('utf8').replace('条件试算 · 演示存档 · 原件可查','新品预览 · 试算与存档')
    (FILES/'index.html').write_text(page,encoding='utf8')
    print(ref.product['name'],len(preview.catalog),[len(c['tables'][0]['rows']) for c in cases])


if __name__=='__main__':
    make()
