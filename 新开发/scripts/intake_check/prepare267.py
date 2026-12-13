"""Build a new local catalog and archive, preserving the previously accepted preview."""
import shutil
import sys
from reference267 import DEV, WORK, PID, SOURCE, Reference, ORIGINAL, digest, save, read

sys.path.insert(0,str(DEV/'apps/illustration-review'))
from intake_preview import APP, CUTOVER, Preview

FILES=WORK/'preview'


def request(key=ORIGINAL, annual=100000, factor=100, ref_id=None):
    sex, age, years = key
    data=dict(sex=sex,age=age,payment_years=years,payment_mode='annual',annual_premium=str(annual),
              dividend_option='paid_up')
    if ref_id:
        data['dividend_scenario_id']=ref_id
    if factor is not None:
        data['dividend_factor']=factor
    return data


def make():
    ref=Reference()
    path=WORK/f'published/{PID}.json.gz'
    docs=[]
    (FILES/'originals').mkdir(parents=True,exist_ok=True)
    for kind in ('prospectus','clause','rate_table','cash_value_table'):
        source=ref.docs[kind]
        pdf=SOURCE/source['pdf']
        dest=FILES/'originals'/f"{source['id']}.pdf"
        if not dest.exists() or digest(dest)!=source['sha256']:
            shutil.copyfile(pdf,dest)
        docs.append(dict(id=source['id'],name=pdf.name,type=kind,sha=source['sha256'],available=True))
    pin=read(CUTOVER/'active.json')
    previous=DEV/'.runtime/intake-266'
    include=[]
    if (previous/'independent/acceptance.json').is_file():
        previous_result=read(previous/'independent/acceptance.json')
        if previous_result['base']==pin:
            assert previous_result['archive']==digest(previous/'preview/data/266.json')
            assert previous_result['candidate']==digest(previous/'published/266.json.gz')
            include.append(266)
    entry=dict(id=PID,name=ref.product['name'],company=ref.product['company'],cases=1,partial=False,current=True,
               refreshed=True,note='终身保障。现金红利用于购买交清增额保险，未披露年度按参考曲线演示。')
    spec=dict(product=PID,include=include,base=pin,entry=entry,snapshot_sha256=digest(path),documents=docs,
              scope='现金红利用于购买交清增额保险。说明书列了 16 年。曲线模式下，其他年度和变更条件的红利是演示假设，不保证实现。保障终身，表末只代表现价表的可查范围。')
    save(FILES/'intake.json',spec)
    preview=Preview(WORK)
    assert preview.search('心意A款')==[entry] and preview.search('267')==[entry]
    options=preview.live.options(PID)
    rid=options['dividends'][0]['id']
    fields=request(ref_id=rid)
    trial=preview.run_trial(PID,fields)
    case=trial['case']
    if not case['tables'] or not case['tables'][0]['rows'] or case['tables'][0]['missing']:
        raise ValueError((trial.get('missing'),trial.get('issue'),[t['missing'] for t in case['tables']]))
    case.update(trialInputs=fields,archive='267-case-1')
    save(preview.item_path(PID),dict(**entry,documents=docs,scenarios=[case]))
    save(FILES/'data/catalog.json',preview.catalog)
    (FILES/'index.html').write_text((APP/'index.html').read_text('utf8').replace(
        '条件试算 · 演示存档 · 原件可查','新品预览 · 试算与存档'),encoding='utf8')
    print(PID,len(preview.catalog),len(case['tables'][0]['rows']),trial['trace'])


if __name__=='__main__':
    make()
