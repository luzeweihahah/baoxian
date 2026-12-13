"""Offline playback of the original annual flow for the exact same requests."""
from inputs import *
from importlib import import_module

def replay():
    sys.path.insert(0,str(BASE/'app'))
    manifest=read(BASE/'manifest.json')['products']
    root=BASE/'materials'
    products={}
    for j in read(LAB/'cases.json'):
        pid=j['pid']
        if pid in products:continue
        mod=import_module('dividend16.'+manifest[pid]['module']+'.module')
        spec=mod.spec(j['sid'],root)
        example=spec['examples'][0]
        answers=[]
        for q in j['cases']:
            req=dict(example,age=q['age'],sex={'男':'male','女':'female'}[q['sex']],pay=q['pay'],term=q['term'],premium=q['premium'])
            try:
                result=mod.compute(j['sid'],root,req)
                col=result['nonguaranteed'][0]
                heading='|'.join(result['headers'][col])
                if '红利' not in heading or '累积' in heading:raise ValueError(heading)
                answers.append(dict(case=q['id'],header=heading,values=[r[col] for r in result['rows']]))
            except Exception as exc:
                print(pid,q['id'],str(exc)[:65]);answers.append(dict(case=q['id'],error=str(exc)[:120]))
        products[pid]=dict(example=example,answers=answers)
        print(pid,len(answers),flush=True)
    save(LAB/'prior.json',products)
if __name__=='__main__':replay()

