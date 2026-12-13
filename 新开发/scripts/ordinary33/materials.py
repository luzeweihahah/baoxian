"""Prepare the pinned subset consumed by the isolated development preview."""
import hashlib
import json
import re
import shutil
from pathlib import Path

HERE=Path(__file__).resolve().parent
DEV=HERE.parents[1]
SRC=DEV/'verified-materials/acceptance-20261212'
AREA=DEV/'.runtime/ordinary33'
CUT=DEV/'.runtime/codex-cutover-20261212'
BASE=CUT/'release-07'
TEAMS={
    'xinhua':(515,516,517,518,531,546,547,550,551,553,556),
    'taiping':(509,522,523,524,525,527,539,540,543,544,545),
    'taikang':(529,530,532,533,534,535,536,537,548,549,555)}
DOCS=dict(terms='clause',brochure='prospectus',rate='rate_table',cash='cash_value_table')
COMPANIES={'新华':'新华人寿保险股份有限公司','国华':'国华人寿保险股份有限公司','和谐':'和谐健康保险股份有限公司',
           '信泰':'信泰人寿保险股份有限公司','农银':'农银人寿保险股份有限公司','人保':'中国人民人寿保险股份有限公司',
           '太平':'太平人寿保险有限公司','泰康':'泰康人寿保险有限责任公司','瑞众':'瑞众人寿保险有限责任公司',
           '大家':'大家人寿保险股份有限公司','百年':'百年人寿保险股份有限公司'}
def read(p):
    return json.loads(p.read_bytes())
def save(p,value):
    p.parent.mkdir(exist_ok=True,parents=True)
    p.write_text(json.dumps(value,ensure_ascii=False,allow_nan=False,default=str,separators=(',',':')),encoding='utf8')
def sha(p):
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def copy_input(src,dst,expected):
    dst.parent.mkdir(parents=True,exist_ok=True)
    if not dst.exists():shutil.copyfile(src,dst)
    if sha(dst)!=expected:raise ValueError('文件摘要不一致 '+str(src))
def scenarios(segments):
    # Distinguish continued rows from a new example that restarts policy years.
    result=[]
    for seg in segments:
        if not result or int(seg['rows'][0][0])<=int(result[-1][-1]['rows'][-1][0]):
            result.append([])
        result[-1].append(seg)
    return result

def footnotes(pdf, groups):
    import pdfplumber
    all_notes=[]
    with pdfplumber.open(pdf) as book:
        for idx,parts in enumerate(groups):
            notes=[]
            last=parts[-1]
            start=last['page']
            stop=groups[idx+1][0]['page']-1 if idx+1<len(groups) else len(book.pages)
            for n in range(start,min(start+1,stop)+1):
                p=book.pages[n-1]
                if n==start:
                    y=last['ys'][-1]+1
                    if y>=p.height:continue
                    p=p.crop((0,y,p.width,p.height))
                text=p.extract_text()
                part=re.split(r'(?:签名栏|【特别提示】|本资料仅供了解|投保人声明|投保人签名|声明：本人|本资料仅供参考|本产品说明书供了解|本公司声明|\n[一二三四五六七八九十]+、)',text,maxsplit=1)
                text=part[0]
                lines=[line.strip() for line in text.splitlines() if line.strip() and not
                       re.fullmatch(r'(?:-\s*)?(?:第\s*)?\d+\s*(?:页.*|-)?',line.strip())
                       and '产品说明书文稿' not in line and '说明书 第' not in line]
                body=''.join(lines)
                if not notes:
                    anchor=re.search(r'^(?:特别说明|温馨提示|本公司重要声明|注|说明)[:：]',body)
                    if not anchor:continue
                    body=body[anchor.end():]
                for sentence in re.split(r'(?<!\d)(?=\d[、.．](?!\d)|[①-⑩])',body):
                    if sentence.strip():notes.append(dict(text=sentence.strip(),kind='source_note',source_ref='brochure',page=n))
                if len(part)>1:break
            all_notes.append(notes)
    # A single common declaration after all examples is a document-level note.
    if len(all_notes)>1 and not any(all_notes[:-1]) and all_notes[-1]:
        all_notes=[all_notes[-1] for _ in groups]
    return all_notes

def prepare():
    base=read(CUT/'active.json')
    if base['release']!=BASE.name or sha(BASE/'seal.json')!=base['sha256']:raise ValueError('基线已切换')
    pins=read(SRC.with_suffix('.pin.json'))['files']
    for f in ('acceptance.json','bindings.json','originals/sources.json'):
        if sha(SRC/f)!=pins[f]:raise ValueError(f)
    users={str(pid):team for team,pids in TEAMS.items() for pid in pids}
    intake={p['id']:p for p in read(SRC/'acceptance.json')['products']}
    published={p.get('source_id',str(p['id'])) for p in read(BASE/'data/catalog.json')}
    if len(users)!=33 or intake.keys()-published!=users.keys():raise ValueError('33 款清单和发布目录不一致')
    bindings={x['id']:x for x in read(SRC/'bindings.json')}
    sources={(x['id'],x['type']):x['sha256'] for x in read(SRC/'originals/sources.json')}
    out=AREA/'inputs'
    records={}
    for i in sorted(users,key=int):
        title=intake[i]['name']
        if '分红型' in title or not bindings[i]['name_match']:raise ValueError(i)
        assets={}
        docs=[]
        files=[f'candidates/{i}/'+f for f in ('brochure.semantics.json','cash.rows.tsv.gz','cash.metadata.json',
                    'terms.layout.json.gz','terms.index.json','brochure.layout.json.gz')]
        files.extend(f'rate-revision/{i}/'+f for f in ('rate.rows.tsv.gz','rate.metadata.json','rate.revised.json.gz'))
        files.append(f'terms-revision/{i}.json')
        for role,kind in DOCS.items():
            path=f'originals/{i}/{role}.pdf'
            if sources[i,role]!=pins[path]:raise ValueError(path)
            docid=int(hashlib.sha256((i+'/'+role).encode()).hexdigest()[:11],16)
            docs.append(dict(type=kind,id=docid,role=role,path=path,available=True,sha=pins[path],name=role+'.pdf'))
            files.append(path)
        for file in files:
            copy_input(SRC/file,out/file,pins[file])
            assets[file]=pins[file]
        segments=read(out/f'candidates/{i}/brochure.semantics.json')
        groups=scenarios(segments)
        records[i]=dict(id=int(i),name=title,company=COMPANIES[title[:2]],module=users[i],page=bindings[i]['page'],
                        documents=docs,assets=assets,segments=len(segments),
                        footnotes=footnotes(out/f'originals/{i}/brochure.pdf',groups),
                        cases=[dict(page=g[0]['page'],pages=[s['page'] for s in g]) for g in groups])
        print(i,end=' ',flush=True)
    save(AREA/'inputs.json',dict(batch=SRC.name,baseline=base,products=records))
    print('inputs ready')
if __name__=='__main__':prepare()
