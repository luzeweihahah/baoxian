"""Build a developer-only preview. No reference scoring, approvals or cutover."""
import shutil
import sys
from materials import AREA,DEV,HERE,TEAMS,read,save,sha
from ui import render
from bridge import Candidate

def build():
    inputs=read(AREA/'inputs.json')
    data=AREA/'bundle'
    if (data/'seal.json').exists():
        raise FileExistsError('已有冻结候选。另存候选并保留旧目录及回执后再构建。')
    render(data/'web')
    src=data/'app'/'ordinary33'
    src.mkdir(exist_ok=True,parents=True)
    shutil.copyfile(HERE/'bridge.py',src/'bridge.py')
    shutil.copyfile(HERE/'serve.py',data/'app/serve.py')
    shutil.copyfile(DEV/'apps/backend-python/baoxian_api/local_delivery.py',data/'app/local_delivery.py')
    sys.path.insert(0,str(data/'app'))
    for team in TEAMS:
        dst=src/team
        dst.mkdir(exist_ok=True)
        for f in (HERE/team).glob('*.py'):
            if f.name!='selftest.py':shutil.copyfile(f,dst/f.name)
        selftest=read(AREA/team/'selftest.json')['products']
        for i,result in selftest.items():
            inputs['products'][i]['rounding']=result.get('within_one_yuan',[])
    save(data/'inputs.json',inputs)
    records=inputs['products']
    app=Candidate(AREA/'inputs',records)
    catalog=[]
    for i,item in records.items():
        options=app.options(i)
        archives=[app.trial(i,ex)['case'] for ex in options['examples']]
        summary=dict(id=int(i),name=item['name'],company=item['company'],cases=len(archives),current=True,
                     refreshed=True,candidate=True,partial=any(a['guarantee_status']=='partial' for a in archives))
        catalog.append(summary)
        save(data/f'data/{i}.json',dict(summary,documents=[{k:v for k,v in d.items() if k!='path'} for d in item['documents']],
              scenarios=archives,review='not_performed',publication='not_published'))
        print(i,end=' ',flush=True)
    save(data/'data/catalog.json',catalog)
    sys.path.insert(0,str(DEV/'apps/illustration-review'))
    from calculation import routing
    save(data/'routing.json',routing(data,records,preview=True))
    shutil.copyfile(DEV/'apps/illustration-review/calculation.py',data/'app/calculation.py')
    print('built',len(catalog),'products',sum(p['cases'] for p in catalog),'examples',flush=True)

def freeze():
    folder=AREA/'bundle'
    if (folder/'seal.json').exists():raise FileExistsError('封存目录已存在')
    for team,ids in TEAMS.items():
        file=AREA/team/'selftest.json'
        tested=read(file)['products']
        if set(tested)!=set(map(str,ids)):raise ValueError(team+' 产品自测记录缺失')
        if sha(HERE/team/'module.py')!=sha(folder/f'app/ordinary33/{team}/module.py'):
            raise ValueError(team+' 构建端有更新，请重新生成候选')
        save(folder/f'worker/{team}.json',read(file))
    if sha(HERE/'bridge.py')!=sha(folder/'app/ordinary33/bridge.py'):raise ValueError('适配器有更新')
    seal={f.relative_to(folder).as_posix():sha(f) for f in sorted(folder.rglob('*')) if f.is_file()}
    save(folder/'seal.json',seal)
    print('candidate',sha(folder/'seal.json'))

if __name__=='__main__':
    build()
    if '--freeze' in sys.argv:freeze()
