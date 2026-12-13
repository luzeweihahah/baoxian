"""Offline release-03 numeric reconciliation. No service imports or connections."""
from collections import Counter, defaultdict
from decimal import Decimal
import gc
import gzip
import hashlib
import json
from pathlib import Path
import sys

if __package__:
    from .numeric_source import source_cells
else:
    from numeric_source import source_cells

ROOT = Path(__file__).resolve().parents[2]
BATCH = ROOT/'verified-materials/batch50-20261212'
HAND = ROOT/'.runtime/lineage-review-20261212/handoff-31'
RELEASE = ROOT/'.runtime/codex-cutover-20261212/release-03'
OUT = ROOT/'.runtime/review-refresh-31/numeric'
MANIFEST = 'e84fb21c68d1f80f394c8970c2b52c5fab3c36fe76f6b1ccad9a5330c1aa9548'
PRIORITY = [17,214,215,220,264]


def check(ok, *args):
    if not ok:
        raise ValueError(args)


def read(p):
    return json.loads(p.read_bytes())


def dump(x):
    return json.dumps(x,sort_keys=True,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode()


def sha(p):
    with p.open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()


def digest(x):
    return hashlib.sha256(dump(x)).hexdigest()


def snapshot(i):
    with gzip.open(RELEASE/f'published/{i}.json.gz') as f:
        return json.load(f)['snapshot']


def amount(x):
    if isinstance(x,list):
        if x[0] != 'value':
            return '#' if '#' in str(x[1]) else x[0]
        x = x[2]
    if x is None:
        return 'missing'
    x = x.strip().replace(',','')
    if not x:
        return 'blank'
    return '#' if '#' in x else Decimal(x)


def key_for(i, cash, s, a):
    m = s['measure']
    if cash:
        role = 'addition' if a['cash_component'] == 'paid_up_addition' else 'cash'
    else:
        role = 'net' if a.get('rate_role') == 'paid_up_purchase_net' or m['quantity']=='paid_up_net_premium' else 'rate'
    y, age, term = a.get('policy_year'), a['age'], a.get('payment_years')
    extra = ()
    if i in (112,315,316,411,412):
        extra = (a['coverage_years'],)
    elif i in (114,268):
        extra = (age+a['coverage_years'],)
    elif i in (115,265):
        extra = (a['coverage_to_age'],)
        if 'plan' in a:
            extra += (a['plan'],)
    elif i == 122:
        years = a['coverage_years']
        if age+years==100:
            extra = ('to100',)
        else:
            check(years == max(15, (74 if a['sex']=='male' else 69)-age), a)
            extra = ('annuity14',)
    elif i == 162:
        extra = (a['term_age'],a['annuity_first']=='after_cooling_off')
        if cash:
            y -= 1
    elif i == 165:
        extra = (a['optional_disability'],)
    elif i == 360:
        extra = (a['annuity_start_age'],)
    elif i == 364:
        extra = (a['responsibility'],)
    elif i == 415:
        extra = (a['payment_term_kind'],)
        check(age+a['coverage_years']==30, a)
    elif i in (16,163,167,213,220) and 'coverage_years' in a:
        check(age+a['coverage_years']==105, a)
    if a.get('payment_mode') and term is not None:
        check(a['payment_mode']==('single' if term==0 else 'annual'), a)
    return (role,age,a['sex'],term,y,*extra)


def positions(i, cash, asset, companions):
    result = asset['result']
    pages = {t['table_id']: t['page'] for t in result['physical_tables']}
    for si,s in enumerate(result['segments']):
        for ri,z in enumerate(s['regions']):
            av = z['axis_values']
            rows = [r for r in range(*z['rows']) if r not in z['exclude_rows']]
            check(len(rows)==len(z['cells']),s['id'])
            cols = []
            for j in range(len(z['cells'][0])):
                col = {k:w[j][0] for k,w in av['columns'].items()}
                col.update({k:w[j] for k,w in z['column_conditions'].items()})
                cols.append(col)
            for u,row in enumerate(z['cells']):
                axes = {k:w[u][0] for k,w in av['rows'].items()}
                for j,v in enumerate(row):
                    val = amount(v)
                    a = s['conditions'] | axes | cols[j]
                    physical = (pages[z['table_id']],rows[u],z['columns'][0]+j)
                    addr = (si,ri,u,j)
                    if isinstance(val,str) and val!='#':
                        yield None, val, addr, physical
                        continue
                    if i==20 and cash and 'sex' not in a:
                        a.update(companions[z['table_id']])
                    yield key_for(i,cash,s,a),val,addr,physical


def index_assets(i, cash, assets):
    companions = {}
    if i==20 and cash:
        for a in assets:
            for s in a['result']['segments']:
                for z in s['regions']:
                    c = z['column_conditions']
                    if 'sex' in c:
                        vals = {k:w[0] for k,w in c.items()}
                        check(all(len(set(w))==1 for w in c.values()),z['table_id'])
                        check(companions.setdefault(z['table_id'],vals)==vals,z['table_id'])
    index = defaultdict(list)
    counts = defaultdict(Counter)
    for a in assets:
        aid = a['artifact_id']
        for k,v,addr,physical in positions(i,cash,a,companions):
            if k is None:
                counts[aid][v]+=1
            else:
                counts[aid]['readable' if v!='#' else 'hash']+=1
                index[k].append((aid,v,addr,physical))
    return index, counts



ENGINE = ROOT/'.runtime/illustration-review/engine-7391c75630e41488b38e5fb4b30a3155ee33d418'


def rebuild(i,x,d):
    """Rebind all in-scope source rows against the archived physical layout."""
    sys.path.insert(0,str(ENGINE))
    from baoxian_api.agent_runtime.numeric_tables import normalize_layout
    from baoxian_api.illustration import Conditions
    from baoxian_api.numeric_illustration import cash_table_values
    from itertools import groupby
    sys.path.pop(0)
    old, = x['cash_values']
    layout = read(BATCH/d['layout'])
    version = sha(BATCH/d['layout'])
    check(layout['source_sha256']==d['sha256'] and
          layout['document_version_id']==old['result']['document_version_id'], i)
    if __package__:
        from .numeric_source import number, sex, pay
    else:
        from numeric_source import number, sex, pay
    segments = {}
    by_mode = {}
    for s in old['result']['segments']:
        c = s['conditions']
        by_mode[c['payment_mode']] = s['measure']
        segments[tuple(sorted(c.items()))] = dict(id=s['id'],conditions=c,measure=s['measure'],regions=[])
    if i==415:
        for s in x['rates'][0]['result']['segments']:
            c = s['conditions'] | dict(cash_component='base',timing='year_end')
            segments.setdefault(tuple(sorted(c.items())),dict(id='cash-'+s['id'],conditions=c,
                                measure=by_mode[c['payment_mode']],regions=[]))
    for table in layout['tables']:
        rows = []
        for j,row in enumerate(table['grid']):
            cells = [a[0].strip() if isinstance(a,list) else '' for a in row]
            if i==315:
                if not any(a in ('男性','女性') for a in cells):
                    continue
                h = next(n for n,v in enumerate(cells) if v in ('男性','女性'))
                term = pay(cells[h-2])
                mode = 'single' if term==0 else 'annual'
                c = dict(payment_mode=mode,payment_years=term,cash_component='base',timing='year_end')
                axes = dict(sex=dict(column=h,values={'男性':'male','女性':'female'}),
                            age=dict(column=h+1,integer=True),policy_year=dict(column=h+2,integer=True),
                            coverage_years=dict(column=h-1,values={cells[h-1]:number(cells[h-1])}))
                col = h+3
            else:
                if cells[0] not in ('男','女'):
                    continue
                age = number(cells[1])
                to_age = '至' in cells[2]
                term = number(cells[2])-age if to_age else pay(cells[2])
                kind = 'to_age18' if to_age else 'fixed_years' if term else 'single'
                c = dict(age=age,sex=sex(cells[0]),payment_mode='annual' if term else 'single',
                         payment_years=term,payment_term_kind=kind,cash_component='base',timing='year_end',
                         coverage_years=x['contract_term']['terminal_age']-age)
                axes = dict(policy_year=dict(column=3,integer=True))
                col = 4
            rows.append((j,tuple(sorted(c.items())),axes,col))
        for (key,axes,col),items in groupby(rows,key=lambda row:row[1:]):
            group=list(items)
            first,last=group[0][0],group[-1][0]
            check(last-first+1==len(group),table['page'])
            seg=segments[key]
            seg.setdefault('evidence',[dict(page=table['page'],table_id=table['table_id'])])
            seg['regions'].append(dict(mode='cross',table_id=table['table_id'],row_axes=axes,
                                      rows=[first,last+1],columns=[col,col+1]))
    result=normalize_layout(layout,revision_id=version,segments=list(segments.values()))
    check(result['status']=='complete',result['status'])
    src = old['source']
    payload = digest(result)
    new = dict(old,result=result,storage_key=old['storage_key'].replace(src['payload_sha256'],payload),
               source=dict(src,layout_sha256=version,layout_revision_id=version,
                           layout_key=src['layout_key'].replace(src['layout_sha256'],version),payload_sha256=payload))
    def as_map(asset):
        return {k:v for k,v,_,_ in positions(i,True,asset,{}) if k}
    before,after=as_map(old),as_map(new)
    check(all(after.get(k)==v for k,v in before.items()),i,'existing value changed')
    added=after.keys()-before.keys()
    rate_keys={k[:4][1:]+k[5:]:v for k,v,_,_ in positions(i,False,x['rates'][0],{}) if k}
    cases=defaultdict(list)
    for k in sorted(added):
        _,age,gender,term,year,axis=k
        check((age,gender,term,axis) in rate_keys, k)
        cases[age,gender,term,axis].append(year)
    probes=[]
    for (age,gender,term,axis),years in cases.items():
        duration=axis if i==315 else x['contract_term']['terminal_age']-age
        condition=Conditions(age=age,sex=gender,payment_mode='annual',payment_years=term,
                             coverage_years=duration,annual_premium=1000)
        if i==415:
            condition._scenario_numeric={'cash_values':{'payment_term_kind':axis}}
        def lookup(a):
            out = cash_table_values(i,[a],condition,range(1,duration+1))
            return {v['source_year']:Decimal(v['cash_value']) for v in out['rows'] if v.get('cash_value') is not None}
        prior=lookup(old)
        for premium in (1000,2375):
            condition.annual_premium=Decimal(premium)
            values=lookup(new)
            check(len(values)==duration and all(y not in prior for y in years),age,gender,axis,len(values))
            for y in range(1,duration+1):
                check(values[y]==after['cash',age,gender,term,y,axis]*premium/1000,y)
            probes.append(dict(age=age,sex=gender,pay=term,axis=axis,premium=premium,
                               previous_years=len(prior),new_years=len(values),restored=[min(years),max(years)],
                               first_amount=str(values[min(years)]),last_amount=str(values[max(years)])))
    return new, dict(added=len(added),conditions=len(cases),existing_unchanged=len(before),probes=probes,
                     engine=str(ENGINE.relative_to(ROOT).as_posix()),function='cash_table_values')

def measure(i,role,m,term):
    """Checked directions from the archived measure declarations, by panel."""
    paid = role in ('net','addition')
    basis = 10000 if i in (114,115,122,217,363) or (paid and i in (411,412)) else 1000
    premium = 'annual_premium' if term else 'single_premium'
    if i==317 or (i==17 and role=='cash'):
        premium = 'annual_premium'  # shared header, single_view adapts the selected column
    if paid:
        unit = 'increased_dividend' if i==20 else 'paid_up_addition'
        if i in (214,264,411,412) and m['denominator']=='sum_assured':
            unit = 'sum_assured'  # fixed paid-up role disambiguates the nominal amount
        qty = 'cash_value' if role=='addition' else ('single_premium' if unit=='sum_assured' else 'paid_up_net_premium')
    elif i in (114,115,162,165,217,262,268):
        qty,unit=('cash_value' if role=='cash' else premium),'sum_assured'
    else:
        qty='cash_value' if role=='cash' else 'sum_assured'
        unit='sum_assured' if role=='cash' and i in (163,164,167) else premium
    check((int(m['basis']),m['unit'],m['quantity'],m['denominator'])==(basis,'CNY',qty,unit),i,role,term,m,qty,unit)


def compare(i,cash,d,assets,project=True):
    f=BATCH/d['structure']
    structure=read(f) if f.suffix!='.gz' else {}
    if structure:
        check(structure['source_sha256']==d['sha256'],i,d['id'])
        if structure.get('layout_sha256'):
            # A wide-proof stream attests the physical layout. It is not itself a layout.
            base=d['layout'] if 'wide-proof' in d['revisions'][-1] else d['revisions'][-1]
            check(sha(BATCH/base)==structure['layout_sha256'],i,'selected revision')
    index,counts=index_assets(i,cash,assets)
    totals,examples=Counter(),defaultdict(list)
    checked=set()
    by_id={a['artifact_id']:a for a in assets}
    rows=defaultdict(list)
    samples={}
    seen=set()
    def note(kind,key,*info):
        totals[kind]+=1
        if len(examples[kind])<2:
            examples[kind].append([key,*info])
    for key,raw,loc in source_cells(i,cash,BATCH/d['revisions'][-1],structure):
        value=amount(raw)
        if isinstance(value,str) and value!='#':
            totals['source_'+value]+=1
            continue
        check(key not in seen,'duplicate original key',i,key)
        seen.add(key)
        totals['source_readable' if value!='#' else 'source_hash']+=1
        totals['source_'+key[0]]+=1
        hits=index.pop(key,None)
        if not hits:
            note('source_only_'+key[0],key,str(value),loc)
            if i==363 and (key[1]+key[4]<=105 or value!=0):
                note('outside_nonpadding',key,str(value),loc)
            continue
        totals['shared']+=1
        check(len({h[0] for h in hits})==len(hits),i,'duplicate inside asset',key)
        for aid,v,addr,physical in hits:
            if value!=v:
                note('different',key,aid,str(v),str(value),loc,physical)
                continue
            si,ri,u,j=addr
            seg=by_id[aid]['result']['segments'][si]
            group=aid,si,key[0],key[3]
            if group not in checked:
                measure(i,key[0],seg['measure'],key[3])
                checked.add(group)
            counts[aid]['same']+=1
            if loc[0]!=physical[0]:
                counts[aid]['remapped_page']+=1
            if value=='#':
                note('preserved_hash',key,aid,loc,physical)
            if str(raw)!=str(v) and value!='#':
                counts[aid]['format_only']+=1
            samples.setdefault(f'{aid}/{key[0]}/{seg["measure"]["denominator"]}',dict(
                key=key,value=str(value),source=loc,snapshot=physical,segment=seg['id'],address=addr))
            if project:
                # Source locator is lossless via the ordinal for jsonl and table index for grid.
                locator=loc[:4] if len(loc)==5 else loc
                rows[aid].append([addr,key,locator,str(value)])
    for key,hits in index.items():
        note('old_only',key,str(hits[0][1]),hits[0][3])
    check(totals['source_readable']==d['readable'] and totals['source_hash']==d['missing'],i,totals,d['id'])
    check(not totals['different'] and not totals['old_only'],i,examples)
    if i not in (115,217,360,363,364) and project:
        check(totals['shared']==len(seen),i,d['id'],examples)
    projections={}
    if project:
        for aid,entries in rows.items():
            path=OUT/f'{i}-{aid}.map.json.gz'
            path.write_bytes(gzip.compress(dump(entries),compresslevel=2,mtime=0))
            projections[aid]=dict(path=path.relative_to(ROOT).as_posix(),sha256=sha(path),cells=len(entries))
    return dict(totals=totals,examples=examples,assets=dict(counts),samples=samples,projections=projections)


ISSUES = {
    115:'仅复核已登记的附险条件，不扩展其他年龄、期间或主附险组合。',
    162:'原件井号保留缺值。年度轴按原列0对应演示第1年转换，案例对照详见 summary.json 的 year_cases。',
    167:'原件井号保留缺值，不折算成零。',
    217:'仅登记45岁男性10年交、最长护理10年的切片。护理责任及其他条件不外推。',
    265:'净费率与增额现价不含方案及交费期轴，保留原有红利适用限制。',
    360:'仅接入选定起领年龄示例，不扩展整份增额、净费率或其他条件。',
    363:'保留原交清增额适用限制。超过现有年度范围的原表零值不据此推导终身后续给付。',
    364:'仅核对已登记的责任、年龄和交费条件，不扩展可选责任。',
}
NOTES = {
    17:'239现价趸交与年交共用表头，候选 single_view 按趸交保费取值。净保险费和增额现价单独按交清增额基本保额计价。',
    20:'46、47的性别和交费年数仅由同版同表48、49对应列恢复用于核对。保留两份旧切片的原始查询限制，不把重复原格计作新增来源。',
    114:'保至年龄按投保年龄加保障年数还原。',
    122:'至100周岁与起领后14年度分别核对，后者核对既有起领日及保障年数变换。',
    162:'按性别、首领方式、至龄、交费期、年龄及原印列号核对续片，演示年减1回到原列。',
    165:'基本责任与含可选责任分开取键。',
    214:'每份按趸交或年交保险费1000元。净费率和增额现价的sum_assured指该段交清增额基本保险金额。',
    215:'费率页注每份趸交或年交保费1000元，现价同按每份。',
    220:'同版费率及现价每份按1000元保费核对。',
    264:'增额分段以1000元交清增额基本保险金额为分母，净保险费独立核对。',
    315:'现价表末页6列，前页8列。按性别所在列对齐末页，重建原有单交与期交段。',
    317:'1612与1613趸交共用年交表头。保留候选 single_view 的趸交适配。',
    363:'交费期间1按趸交还原。另列未接入年度，逐格验证是否均为年龄加年度大于105的零值。',
    411:'基础段每1000元趸交保费，交清增额段每10000元交清增额基本保险金额。',
    412:'同原格多版费率、现价按角色去重。净费率与增额现价均按每万元交清增额基本保险金额。',
    415:'交至18岁按18减投保年龄取交费年数，并保留交至年龄标识。与同年数固定交费分开，按同版原格重建全部续页。',
}


def apply(pid,snapshot):
    """Use only the compact prebuilt projections. No reads of the source archive."""
    report=read(OUT/f'{pid}.json')
    check(snapshot['product_id']==pid==report['pid'] and snapshot['edition']==report['edition'],pid)
    for group in ('rates','cash_values'):
        assets=snapshot[group]
        docs=report['documents'][group]
        check(len(assets)==len(docs['references']),pid,group)
        for n,asset in enumerate(assets):
            aid=str(asset['artifact_id'])
            ref=docs['references'][aid]
            check(asset['source']==ref['old'],pid,aid,'wrong input reference')
            if ref.get('replacement'):
                path=ROOT/ref['replacement']['path']
                check(sha(path)==ref['replacement']['sha256'],path)
                asset=assets[n]=json.loads(gzip.decompress(path.read_bytes()))
            check(asset['source']==ref['new'],pid,aid)
            projection=docs['projections'][aid]
            path=ROOT/projection['path']
            check(sha(path)==projection['sha256'],path)
            segments=asset['result']['segments']
            entries=json.loads(gzip.decompress(path.read_bytes()))
            check(len(entries)==projection['cells'],pid,aid)
            for (si,ri,u,j),key,loc,raw in entries:
                row=segments[si]['regions'][ri]['cells'][u]
                cell=row[j]
                if raw=='#':
                    check(amount(cell)=='#',pid,key)
                elif isinstance(cell,str) and cell==raw:
                    row[j]=raw
                else:
                    check(amount(cell)==Decimal(raw),pid,key,loc)
            del entries
            asset['verified_mapping']=dict(projection=projection,revision=docs['source']['revision'],
                                           structure=docs['source']['structure'])
    return snapshot


def proof(path,expected):
    check(sha(path)==expected,path)
    return dict(path=path.relative_to(ROOT).as_posix(),sha256=expected)



def coefficient_audit(x,doc,evidence):
    """Dimensionless values in a distinct asset. No changes to clause references."""
    import re
    artifact=x['coefficient_artifacts']['5']
    r=artifact['result']
    check(r['source_sha256']==doc['sha256']==artifact['source']['source_sha256'] and
          digest(r)==artifact['source']['payload_sha256'],'coefficient source')
    layout=read(BATCH/doc['layout'])
    page=r['physical_tables'][0]['page']
    table,=[t for t in layout['tables'] if t['page']==page and '保险期间至' in str(t['grid'][0])]
    grid=table['grid']
    end=int(re.search(r'\d+',grid[0][0][0])[0])
    expected={}
    for j,cell in enumerate(grid[1][1:],1):
        if cell!=-1:
            gender={'男性':'male','女性':'female'}[cell[0]]
        label=grid[2][j][0]
        term=0 if '一次' in label else int(re.search(r'\d+',label)[0])
        for k,row in enumerate(grid[3:],3):
            expected[int(row[0][0]),gender,term]=(k,j,amount(row[j][0]))
    counts=Counter()
    samples=[]
    for s in r['segments']:
        c=s['conditions']
        check(s['measure']==dict(quantity='clause_coefficient',unit='1',basis=None,denominator=None),s['id'])
        for z in s['regions']:
            axes=z['axis_values']['rows']
            for j,row in enumerate(z['cells']):
                age=axes['age'][j][0]
                check(age+axes['coverage_years'][j][0]==end==c['coverage_end_age'],s['id'],age)
                key=age,c['sex'],c['payment_years']
                y,col,val=expected.pop(key)
                check((y,col)==(z['rows'][0]+j,z['columns'][0]) and val==amount(row[0]),key)
                counts['blank' if val=='blank' else 'value']+=1
                if not j:
                    samples.append([key,y,col,str(val)])
    check(not expected,'coefficient coverage')
    return dict(artifact_id=artifact['artifact_id'],original=artifact['source'],pdf=evidence(doc['pdf']),
                layout=evidence(doc['layout']),table_id=table['table_id'],page=page,counts=counts,samples=samples,
                note='仅复核无量纲满期系数及空白。原 mapping-input-v1 引用不变，不计入72份费率及现价资产。')

def build(i,docs,manifest,archive,seal):
    file=f'published/{i}.json.gz'
    baseline=proof(RELEASE/file,seal[file])
    brochure=proof(HAND/manifest['file'],manifest['merged_sha256'])
    check(docs['prospectus']['sha256']==manifest['source_sha256'],i)
    x=snapshot(i)
    report=dict(pid=i,edition=x['edition'],baseline=baseline,brochure=brochure,
                issues=[ISSUES[i]] if i in ISSUES else [],notes=NOTES.get(i,''),documents={})
    def evidence(f):
        return proof(BATCH/f,archive[f]['sha256'])
    for cash,group,t in [(False,'rates','rate_table'),(True,'cash_values','cash_value_table')]:
        d=docs[t]
        src=dict(document_id=d['id'],pdf=evidence(d['pdf']),revision=evidence(d['revisions'][-1]),
                 structure=evidence(d['structure']))
        if 'wide-proof' in d['revisions'][-1]:
            src['physical_layout']=evidence(d['layout'])
            summary=next(v for v in d['review_evidence'] if 'wide-summary' in v)
            src['scope']=evidence(summary)
            check(read(BATCH/summary)['total']['exact']==d['readable'],i,t)
        if d['structure'].endswith('.gz'):
            src['scope']=evidence(d['review_evidence'][0])
        check(src['pdf']['sha256']==d['sha256'],i,d['id'])
        group_assets=x[group]
        refs={}
        for a in group_assets:
            s=a['source']
            check(s['product_id']==i and s['document_id']==d['id'] and
                  s['source_sha256']==a['result']['source_sha256']==d['sha256'],i,s)
            check(digest(a['result'])==s['payload_sha256'],i,s['document_id'])
            refs[a['artifact_id']]=dict(old=s,new=s,storage_before=a['storage_key'],storage_after=a['storage_key'],
                measures=list({digest(seg['measure']):seg['measure'] for seg in a['result']['segments']}.values()),
                segments=len(a['result']['segments']))
        if i in (315,415) and cash:
            prior=compare(i,cash,d,group_assets,False)
            src['physical_layout']=evidence(d['layout'])
            new,impact=rebuild(i,x,d)
            report['impact']=impact
            report['before']=prior
            path=OUT/f'{i}-cash.json.gz'
            path.write_bytes(gzip.compress(dump(new),compresslevel=3,mtime=0))
            refs[new['artifact_id']].update(new=new['source'],storage_after=new['storage_key'],
                segments_after=len(new['result']['segments']),replacement=dict(path=path.relative_to(ROOT).as_posix(),sha256=sha(path)))
            group_assets=[new]
        comparison=compare(i,cash,d,group_assets)
        report['documents'][group]=dict(source=src,references=refs,**comparison)
    if i==114:
        report['coefficient']=coefficient_audit(x,docs['clause'],evidence)
    restored=report.get('impact',{}).get('added',0)
    amounts=sum(a['totals']['shared']-a['totals'].get('source_hash',0) for a in report['documents'].values())
    report['status']='changed' if restored else 'pending' if report['issues'] else 'verified'
    report['summary']=f'同版原件按业务键核对{amounts:,}个可读原格，原有已接金额一致。'
    if restored:
        report['summary']+=f'补接{restored}个缺失现价格，涉及{impact["conditions"]}组已登记费率条件，原额及变额均通过。'
    else:
        report['summary']+='已接范围内无数值导致的价格变化。'
    if report['issues']:
        report['summary']+=report['issues'][0]
    out=OUT/f'{i}.json'
    out.write_bytes(dump(report))
    apply(i,x)
    for group in ('rates','cash_values'):
        for asset in x[group]:
            check(asset['verified_mapping']['projection']['cells']>0,i)
            check(digest(asset['result'])==asset['source']['payload_sha256'],i,'replay digest')
    print(i,report['status'],amounts,restored,flush=True)


def main():
    OUT.mkdir(exist_ok=True,parents=True)
    check(sha(HAND/'manifest.json')==MANIFEST,'handoff')
    m=read(HAND/'manifest.json')
    check(sha(RELEASE/'seal.json')==m['baseline']['sha256'],'release seal')
    seal=read(RELEASE/'seal.json')
    catalog=read(BATCH/'catalog.json')
    check(sha(BATCH/'files.sha256.json')==catalog['archive_index_sha256'],'archive index')
    archive=read(BATCH/'files.sha256.json')
    docs={d['id']:d['documents'] for d in catalog['products']}
    entries={p['product_id']:p for p in m['products']}
    ids=PRIORITY+[i for i in entries if i not in PRIORITY]
    import traceback
    errors=[]
    for i in list(map(int,sys.argv[1:])) or ids:
        try:
            build(i,docs[i],entries[i],archive,seal)
        except Exception:
            traceback.print_exc()
            errors.append(i)
        gc.collect()
    check(not errors,errors)


if __name__=='__main__':
    main()
