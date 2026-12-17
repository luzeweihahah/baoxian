"""Bind the verified workbook set and prepare native, input-only replay copies."""
from pathlib import Path
import sys, json, hashlib, shutil, gzip, re, zipfile
from collections import defaultdict

DEV = Path(__file__).resolve().parents[2]
LAB = DEV / '.runtime/dividend-basis-lab'
EXCEL = DEV / 'verified-materials/excel-batch-20261212'
BASE = DEV / '.runtime/codex-cutover-20261212/release-12'
DEFAULT_SOURCE = Path.home() / 'Desktop/要计算产品20250509'
sys.path.insert(0,str(DEV/'.runtime/dividend-study-1212/libs'))
from python_calamine import CalamineWorkbook

def read(path):
    return json.loads(path.read_bytes())

def save(path, value):
    path.parent.mkdir(exist_ok=True,parents=True)
    path.write_text(json.dumps(value,ensure_ascii=False,allow_nan=False,indent=2),encoding='utf8')

def axis_rows(source_id):
    with gzip.open(BASE/f'materials/rate-revision/{source_id}/rate.rows.tsv.gz','rt',encoding='utf8') as f:
        for line in f:
            role,sex,age,pay,term,_,rate,*_=line.split('\t')
            if role=='basic' and rate and float(rate)>0:
                yield sex,int(age),int(pay),'105' if term=='-' else term

def layout(b):
    """Worksheet headers select a reader. The last two column refs are year and measurement."""
    names=b.sheet_names
    if '投保信息' in names and names[2].endswith('演示数据'):
        headings=list(next(r for r in b.get_sheet_by_index(2).iter_rows() if '保单年度' in r))
        pay='交费期间' in headings
        term='保险期间' in headings
        if pay and term:
            return 'mixed_term',1,2,9,'B','J'
        if pay:return 'mixed_life',1,2,8,'B','J'
        if term:return 'single_term',1,2,9,'B','K'
    if '基本保额对应部分' in names:return 'base_cash',1,1,17,'B','I'
    if '基础数据 (2)' in names:return 'single_matrix',1,1,19,'B','G'
    if '基础数据' in names and 'qx' in names:return 'year_cash',4,4,17,'B','H'
    if '周年红利（中）' in names:
        heading=list(next(b.get_sheet_by_name('周年红利（中）').iter_rows()))
        if '保险期间' in heading:return 'hundred_term',1,1,27,'A','I'
        return 'hundred_life',1,1,28,'A','I'
    if 'DIV_SYS' in names:
        heading=list(next(b.get_sheet_by_name('DIV_SYS').iter_rows()))
        if 'rb' in heading:return 'rb',1,names.index('Cal')+1,8,'C','M'
        if 'cd' in heading:return 'cd',1,names.index('Cal')+1,8,'C','N'
    if '累计红利保额' in names:
        # One template links the accumulated red bonus; the other links annual cash.
        sh=b.get_sheet_by_name('计算器')
        hdr=''.join(str(v) for j,r in enumerate(sh.iter_rows()) if j in (7,8,9) for v in r[:13])
        is_cash='现金红利' in hdr
        return ('amount_cash' if is_cash else 'amount_cum'),1,names.index('计算器')+1,11,'A',('J' if is_cash else 'K')
    if '基础数据红利演示公式及假设' in names:return 'reserve',1,1,11,'A','J'
    raise ValueError(names)

def settings(family,sex,age,pay,term,premium):
    if family in ('mixed_life','mixed_term','single_term'):
        cells={'F7':sex,'I7':age,'H11':premium}
        if family!='mixed_life':cells['D11']=term+'年'
        if family!='single_term':cells['F11']='一次交清' if pay==1 else f'{pay}年交'
        return cells
    if family=='base_cash':return {'C2':age,'C3':sex,'C4':pay,'C5':premium}
    if family=='single_matrix':return {'D6':age,'D7':sex,'D8':int(term),'D9':premium}
    if family=='year_cash':return {'E6':age,'E7':{'男':'M','女':'F'}[sex],'E8':pay,'E9':premium,'E11':1}
    if family=='hundred_term':return {'G20':sex,'L20':age,'G23':term+'年','K23':premium}
    if family=='hundred_life':return {'G20':sex,'L20':age,'I23':'趸交' if pay==1 else f'{pay}年交','K23':premium}
    if family=='rb':return {'C5':age,'E5':sex,'C6':premium,'E6':pay,'C7':1}
    if family=='cd':return {'D4':age,'D5':sex,'D6':pay,'D8':premium}
    if family.startswith('amount_'):return {'D13':age,'F13':sex,'D14':premium,'F14':pay,'F15':1}
    if family=='reserve':return {'A6':age,'C6':sex,'E6':pay,'H6':premium,'I6':int(term)}
    raise ValueError(family)

def prepare(source=DEFAULT_SOURCE):
    products=read(EXCEL/'products.json')
    manifest=read(BASE/'manifest.json')['products']
    bound={r['source_id']:pid for pid,r in manifest.items() if r.get('source_id')}
    folder=LAB/'copies'
    folder.mkdir(exist_ok=True,parents=True)
    jobs=[]
    for ref in read(EXCEL/'workbooks.json'):
        i=ref['id']
        if ref['status']!='bound' or i not in bound or '分红' not in products[i]['name']:continue
        pid=bound[i]
        filename=ref['file']
        key=pid+'-'+ref['sha256'][:10]
        src=source/filename
        dst=folder/(key+src.suffix)
        if not dst.exists():shutil.copyfile(src,dst)
        # The original is outside this checkout and may have been replaced since binding.
        with dst.open('rb') as f:
            if hashlib.file_digest(f,'sha256').hexdigest()!=ref['sha256']:raise ValueError(filename+' changed')
        with zipfile.ZipFile(dst) as z:
            if any(re.search(r'vbaproject|macrosheet|connections[.]|/querytables/',n,re.I) for n in z.namelist()):
                raise ValueError(filename+' needs static review')
        b=CalamineWorkbook.from_path(str(dst))
        family,ins,outs,first,year,amount=layout(b)
        cases=[]
        old=read(BASE/f'data/{pid}.json')['scenarios'][0]['trialInputs']
        ref_age=old['age'];ref_sex={'male':'男','female':'女'}[old['sex']]
        selected=defaultdict(list)
        for sex,age,pay,term in axis_rows(i):selected[term,pay].append((sex,age))
        for (term,pay),allowed in sorted(selected.items()):
            focus=(ref_sex,ref_age) if (ref_sex,ref_age) in allowed else ('女',40)
            alt=('男' if focus[0]=='女' else '女',30)
            for purpose,(sex,age),premium in [('同龄',focus,100000),('变额',focus,200000),('跨年龄性别',alt,50000)]:
                if (sex,age) not in allowed:sex,age=min(allowed,key=lambda k:(abs(k[1]-age),k[0]!=sex))
                write=settings(family,sex,age,pay,term,premium)
                cases.append(dict(id=str(len(cases)+1),purpose=purpose,sex=sex,age=age,pay=pay,term=term,premium=premium,write=write))
        jobs.append(dict(key=key,source='copies/'+dst.name,file=filename,sha256=ref['sha256'],pid=pid,sid=i,
            title=products[i]['name'],family=family,inputSheet=ins,outputSheet=outs,outputName=b.sheet_names[outs-1],
            first=first,last=first+105,columns=[year,amount],cases=cases))
        print(pid,family,len(cases),flush=True)
    if len({j['pid'] for j in jobs})!=16:raise ValueError('incomplete bound set')
    save(LAB/'cases.json',jobs)
if __name__=='__main__':prepare(Path(sys.argv[1]) if len(sys.argv)>1 else DEFAULT_SOURCE)



