"""Bounded readback for a sealed four-document acceptance folder. Never publish."""
import argparse
from hashlib import file_digest
import json
from pathlib import Path
import re

def digest(file):
    with file.open('rb') as stream:
        return file_digest(stream,'sha256').hexdigest()

def require(ok,message):
    if not ok:
        raise ValueError(message)

def read(file):
    return json.loads(file.read_bytes())

def inspect(folder,pin,product=None):
    index=folder.with_name(folder.name+'.pin.json')
    require(digest(index)==pin,'封存清单摘要不符')
    files=read(index)['files']
    def bound(name):
        p=folder/name
        require(name in files and p.resolve().is_relative_to(folder) and digest(p)==files[name],name+' 缺失或摘要不符')
        return p
    def rows(name):
        data=read(bound(name))
        data=data['products'] if isinstance(data,dict) else data
        result={r['id']:r for r in data}
        require(len(result)==len(data),name+' 有重复产品')
        return result
    sources=read(bound('originals/sources.json'))
    docs={(r['id'],r['type']):r['sha256'] for r in sources}
    ids={i for i,_ in docs}
    require(ids and len(docs)==len(sources) and set(docs)=={(i,k) for i in ids for k in ('rate','cash','terms','brochure')},'原件范围不完整')
    main=rows('acceptance.json')
    texts=rows('terms-result.json')
    tables=rows('brochure-result.json')
    require(ids==set(main)==set(texts)==set(tables),'回执范围不一致')
    if product:require(product in ids,'本批无该产品，未切换到其他批次')
    result=[]
    for i in sorted([product] if product else ids):
        require(re.fullmatch('[A-Za-z0-9_-]+',i),'产品编号非法')
        for k in ('rate','cash','terms','brochure'):
            path=f'originals/{i}/{k}.pdf'
            bound(path)
            require(files[path]==docs[i,k],path)
        for kind,checkdir,loc in [('rate','rate-v2','rate-revision'),('cash','cash','candidates')]:
            r=read(bound(f'diff/{checkdir}/{i}.json'))
            src=f'{loc}/{i}/{kind}.rows.tsv.gz'
            ref=f'blind-{kind}/{i}.rows.tsv.gz'
            bound(src)
            bound(ref)
            require(r['id']==i and r['source']==docs[i,kind] and
                    r['candidate']==files[src]==main[i]['pdf'][kind]['pin'] and
                    r['independent']==files[ref],i+' '+kind+' 版本不一致')
            require(r['key_pass'] and r['unique_left']==r['unique_right']>0,i+' '+kind+' 需复核结构差异')
        for k in ('terms','brochure'):
            bound(f'blind-text/{i}.{k}.json')
            parsed=read(bound(f'candidates/{i}/{k}.parse.json'))
            checkfile=f'candidates/{i}/{k}.layout.json.gz'
            bound(checkfile)
            require(parsed['source']==docs[i,k] and parsed['candidate']==files[checkfile],i+' 正文版本不一致')
        bound(f'candidates/{i}/brochure.semantics.json')
        bound(f'terms-revision/{i}.json')
        sections=read(bound(f'clause-audit/{i}.json'))['sections']
        t,b=texts[i],tables[i]
        require(t['pages']>0 and not t['issues'] and len(sections)==t['sections']>0 and
                all(not s['issues'] for s in sections),i+' 章节定位待核')
        require(b['status']=='pass' and not b['issues'] and b['counts']['slots']>0,i+' 演示表结构待核')
        result.append(dict(id=i,name=main[i]['name'],sections=t['sections'],segments=main[i]['segments']))
    return dict(products=len(result),documents=len(result)*4,sections=sum(x['sections']for x in result),
                segments=sum(x['segments']for x in result),scope='表格结构与章节定位',details=result)

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('folder',type=Path)
    ap.add_argument('--product')
    modes=ap.add_mutually_exclusive_group(required=True)
    modes.add_argument('--brief',action='store_true')
    modes.add_argument('--receipt-only',metavar='PIN')
    ap.add_argument('--json',action='store_true')
    args=ap.parse_args()
    if args.brief:
        if not args.product or not re.fullmatch('[A-Za-z0-9_-]+',args.product):
            ap.error('指定单款编号 --product')
        print(f'仅查原件 {args.folder}/originals/{args.product}/。独立清点表区、行列、表头、表注、续页和正文层级、阅读顺序，只验结构。不得读取候选、历史、评分或工作簿，不做金额或业务校验。先封存原件侧记录，简报未覆盖项和差异坐标。')
        return
    try:
        info=inspect(args.folder.resolve(),args.receipt_only,args.product)
    except (ValueError,KeyError,OSError,TypeError) as exc:
        print('未确认，需复核：'+str(exc)[:180])
        raise SystemExit(2)
    if args.json:print(json.dumps(info,ensure_ascii=False))
    else:print(f"{info['products']} 款、{info['documents']} 份，表格结构与章节定位回执一致，演示 {info['segments']} 段、章节 {info['sections']} 项。未核全文阅读顺序及发布状态。")

if __name__=='__main__':main()

