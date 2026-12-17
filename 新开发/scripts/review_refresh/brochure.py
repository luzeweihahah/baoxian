"""Offline release-03 brochure rebuild. Run from 新开发 using the local venv.

Only the CLI reads the releases. apply() uses one small prebuilt patch and
does not replace the caller's evidence, source records or numeric profiles.
"""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from decimal import Decimal
from graphlib import TopologicalSorter
from hashlib import sha256
from pathlib import Path
import gc
import gzip
import json
import re
import sys
import unicodedata

ROOT = Path(__file__).resolve().parents[2]
RUN = ROOT / '.runtime'
LINE = RUN / 'lineage-review-20261212'
HAND = LINE / 'handoff-31'
REL = RUN / 'codex-cutover-20261212/release-03'
SAVED = ROOT / 'verified-materials/batch50-20261212'
OUT = RUN / 'review-refresh-31/brochure'
ENGINE = 'engine-7391c75630e41488b38e5fb4b30a3155ee33d418'
PIN = 'e84fb21c68d1f80f394c8970c2b52c5fab3c36fe76f6b1ccad9a5330c1aa9548'
PRIORITY = [17, 214, 215, 220, 264]
FIR = 'full_illustration_registration'
LIMITS = {
    162: '现价等原件井号缺证，保留缺失及依赖限制，不以演示数字补齐。',
    167: '原件井号保留缺失，不以演示数字补齐。',
    217: '事件年龄不作投保年龄，护理与生命尊严给付分别保留，主险独立输入不足。',
    265: '未披露年度和增额依赖未补齐，不从累计额反推缺年。',
    363: '交通额外给付独立，周年边界和未披露红利仍按原限制处理。',
}


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def read(path):
    return json.loads(path.read_bytes())


def sha(data):
    return sha256(data).hexdigest()


def encode(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def dump(path, data):
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + '\n', encoding='utf8')
    temp.replace(path)


def identity(t):
    return t['table_key'], t['case_id']


def projection_id(projected, refs=False):
    # Exclude text, evidence and derived numeric profiles managed by other steps.
    keys = ('column_key', 'headers', 'scenario', 'category', 'value_type')
    if refs:
        keys += ('evidence_refs',)
    return sha(encode([[(identity(t), t['regions'], t['conditions'],
                        [[c[k] for k in keys]
                         for c in t['columns']]) for t in projected['registration']['tables']],
                       projected['published_tables']]))


def apply(pid: int, snapshot: dict):
    """Patch the in-memory internal snapshot without reading any PDF or release."""
    patch = json.loads(gzip.decompress((OUT / f'{pid}.map.json.gz').read_bytes()))
    projected = snapshot[FIR]
    reg = projected['registration']
    require(pid == snapshot['product_id'] == reg['product_id'] == patch['pid'] and patch['manifest'] == PIN,
            'brochure patch identity mismatch')
    source = reg['sources']['brochure']
    require(source['source_sha256'] == patch['source'] and source['layout_sha256'] in patch['layouts'],
            'unexpected brochure source')
    before = projection_id(projected,patch.get('links'))
    if before == patch['after']:
        return
    require(before == patch['before'], f'unexpected release-03 table data #{pid}')
    for t, edit in zip(reg['tables'], patch['tables'], strict=True):
        require(identity(t) == identity(edit), 'table mismatch')
        t['regions'] = edit['regions']
        t['conditions'].update(edit['conditions'])
        for c in t['columns']:
            c.update(edit['columns'].get(c['column_key'], {}))
    projected['published_tables'] = patch['published_tables']
    require(projection_id(projected,patch.get('links')) == patch['after'], 'projection digest mismatch')


def compact(s):
    return ''.join(unicodedata.normalize('NFKC', str(s)).split()).lower()


def path_key(path):
    return tuple(map(compact, path))


def facts(w):
    return {k: str(v[0] if isinstance(v, list) else v) for k, v in w.get('facts', w.get('case')).items()}


def num(s):
    return int(s) if s.isdigit() else '零一二三四五六七八九十'.index(s)


def fits(w, t, contract):
    f, c = facts(w), t['conditions']
    if f['unit'] not in ('元', '人民币元') or int(f['age']) != c['age'] or {'男':'male','女':'female'}[f['sex']] != c['sex']:
        return False
    if 'case' in f and int(re.search(r'\d+$', t['case_id'])[0]) != num(f['case']):
        return False
    if ('single_pay' in f) != (c.get('payment_mode') == 'single'):
        return False
    if 'single_pay' not in f and num(f.get('payment_years', f.get('years'))) != c['payment_years']:
        return False
    for field, key in [('premium', 'single_premium' if 'single_pay' in f else 'annual_premium'), ('insured','basic_amount')]:
        if field in f and key in c and Decimal(f[field]) != Decimal(c[key]):
            return False
    if 'policy_amounts' in f:
        for pair in f['policy_amounts'].split('|'):
            name, amount = pair.split('=')
            if Decimal(c['basic_amount' if '附加' in name else 'main_basic_amount']) != Decimal(amount):
                return False
    if 'payout' in f and c.get('dividend_method') not in {
        '累积生息': ('accumulate',), '现金领取': ('cash',),
        '购买交清保额': ('paid_up','addition'), '购买交清增额保险': ('paid_up','addition')
    }[f['payout']]:
        return False
    if 'frequency' in f and {'年领':'annual'}[f['frequency']] not in [
            c.get(k) for k in ('receipt_frequency','annuity_frequency','care_frequency')]:
        return False
    if 'start_age' in f and int(f['start_age']) not in (c.get('receipt_age'), c.get('annuity_start_age')):
        return False
    if 'plan' in f and num(f['plan']) != c['plan']:
        return False
    if 'responsibility' in f and f['responsibility'] != c.get('responsibility'):
        if c.get('optional_disability') != f['responsibility'].startswith('可选'):
            return False
    duration = f.get('duration','')
    if duration.endswith('终身') and contract and contract['kind'] != 'whole_life':
        return False
    if duration.endswith('年') and int(duration[:-1]) != c['coverage_years']:
        return False
    terminal = f.get('end_age') or (re.search(r'\d+',duration)[0] if duration.endswith('岁') else None)
    if terminal and int(terminal) not in (c.get('coverage_to_age'), c.get('term_age'),
                                          c['age'] + c.get('coverage_years',0), (contract or {}).get('terminal_age')):
        return False
    return True


def pair_regions(reg, previous, layout, ref):
    """Anchor old regions on case + page + axis sequence. Only inherit a missing
    continuation if both the independent and merged tables identify the parent."""
    physical = [z for z in layout['tables'] if 'illustration_review' in z]
    paired, by_ref = {}, {}
    for w in ref['tables']:
        top = w['top'] if 'top' in w else w['bbox'][1]
        z, = [v for v in physical if v['page'] == w['page'] and abs(v['bbox'][1]-top) <= 1.5]
        physical.remove(z)
        require([path_key(p) for p in z['illustration_review']['column_header_paths']] ==
                [path_key(p) for p in w['paths']], w['id'])
        paired[w['id']] = (w,z)
    require(not physical, 'unclaimed physical table')
    for index,t in enumerate(reg['tables']):
        for r in t['regions']:
            old = previous[r['table_id']]
            axis = [str(old['grid'][k][r['year_column']][0]) for k in range(*r['rows'])]
            match, = [w for w,z in paired.values() if w['page'] == r['page'] and
                      fits(w,t,reg.get('contract_term')) and [str(row[0]) for row in w['rows']] == axis]
            require(match['id'] not in by_ref, 'duplicate region match')
            by_ref[match['id']] = (index,r)
    for key,(w,z) in paired.items():
        if key in by_ref:
            continue
        parent = w.get('parent')
        require(parent in by_ref and z.get('continuation_of') == paired[parent][1]['table_id']
                and facts(w) == facts(paired[parent][0]) and w['paths'] == paired[parent][0]['paths'],
                f'unresolved missing region {key}')
        by_ref[key] = (by_ref[parent][0], None)
    return [(idx, r, *paired[key]) for key in paired for idx,r in [by_ref[key]]]


def map_columns(t, z, edits):
    leaf = z['illustration_review']['column_header_paths']
    lookup = {path_key(p):j for j,p in enumerate(leaf)}
    require(len(lookup) == len(leaf) == len(t['columns']), 'ambiguous header')
    mapping = {}
    for col in t['columns']:
        k = col['column_key']
        path = path_key(col['headers'])
        if path not in lookup and col['value_type']=='text' and '/'.join(path) == compact(leaf[0][0]):
            # A composite axis is one printed cell, never two independent axes.
            path = path_key(leaf[0])
            edits.append(dict(column=k, field='headers', before=col['headers'], after=leaf[0]))
            col['headers'] = leaf[0]
        j = mapping[k] = lookup[path]
        if set(path) & {'保证利益演示', '保证利益'}:
            if col['scenario'] != 'guaranteed':
                require(col['category']=='guaranteed' and not col['binding']['published_display'], 'uncertain guarantee')
                edits.append(dict(column=k, field='scenario', before=col['scenario'], after='guaranteed'))
                col['scenario'] = 'guaranteed'
            if col['category']=='non_guaranteed':
                require(col['binding']['result_key']=='normal.zero' and
                        all(Decimal(v[j][0]) == 0 for v in z['grid'][len(z['header_rows']):]), 'uncertain zero')
                edits.append(dict(column=k, field='category', before=col['category'], after='guaranteed'))
                col['category'] = 'guaranteed'
        if set(path) & {'红利利益演示','红利演示','红利利益'}:
            require(col['scenario'] != 'guaranteed' and col['category'] in ('non_guaranteed','total'), 'dividend role')
    require(sorted(mapping.values())==list(range(len(leaf))), 'unmapped column')
    return mapping


def geometry(t,r):
    if t is None:
        return None
    return dict(table_id=t['table_id'], page=t['page'], rows=r['rows'], bbox=t.get('bbox'),
                edges_sha256=sha(encode([t.get('x_edges'),t.get('y_edges')])),
                x_edges=t.get('x_edges'),y_edges=t.get('y_edges'))


def rebuild_region(t, old_r, w, z, old_table, ptab, old_ptab, counts, edits):
    from baoxian_api.full_illustration_runtime import _published
    from baoxian_api.independent_audit.labels import axis
    cols = map_columns(t,z,edits)
    h = len(z['header_rows'])
    require(z['header_rows']==list(range(h)) and h+len(w['rows'])==len(z['grid']),w['id'])
    region = dict(deepcopy(old_r or t['regions'][-1]), table_id=z['table_id'], page=z['page'],
                  rows=[h,len(z['grid'])], columns=cols, year_column=0)
    before = {row['policy_year']:row for row in old_ptab['rows']}
    proof = dict(reference=w['id'], parent=w.get('parent'), facts=facts(w), columns=cols,
                 paths=w['paths'], before=geometry(old_table,old_r), after=geometry(z,region),
                 years=[], samples=[], amounts=0, missing=0)
    if 'anchor' in w:
        proof.update(anchor=w['anchor'],context_page=w['context_page'],
                     ocr_verified=len(z['ocr_cell_evidence']))
    if not old_r:
        counts['added_regions']+=1
    elif proof['before'] != proof['after']:
        counts['geometry_or_id_changes']+=1
    indices = []
    for i,row in enumerate(w['rows'],h):
        grid = z['grid'][i]
        require([c[0] for c in grid] == row, (w['id'], i))
        parts = compact(row[0]).split('/')
        require((len(parts)==2) == (region['year_axis_format']=='year_slash_age'), 'axis conflict')
        y = int(parts[0])
        age = int(parts[1]) if len(parts)==2 else None
        proof['years'].append(row[0])
        pred = before.get(y)
        require(bool(pred)==bool(old_r), 'unexpected row addition')
        if pred:
            require((pred['attained_age'],pred['year_axis_raw']) == (age,row[0]), 'axis mismatch')
        else:
            counts['added_rows']+=1
        cells = {}
        for col in t['columns']:
            k = col['column_key']
            j = cols[k]
            role = axis(list(path_key(w['paths'][j])))
            require(bool(role) == (col['value_type']!='amount'), ('axis classification',w['id'],k))
            if role and (role=='age' or age is not None):
                end = col['binding']['path'][-1]!='policy_year_start_age'
                require((age if age is not None else int(row[j])) == int(facts(w)['age'])+y-int(not end),
                        ('age binding',w['id'],j,y))
            if not role:
                require('CNY' in col['unit'], 'unexpected amount unit')
            coord = dict(page=z['page'], table_id=z['table_id'], row=i,column=j)
            cell = cells[k] = dict(_published(row[j],col), raw=row[j],source_ref=t['source_ref'],location=coord)
            is_amount = cell['amount'] is not None
            counts['cells']+=1
            if is_amount:
                proof['amounts']+=1
                counts['amounts']+=1
            elif not role:
                proof['missing']+=1
                counts['markers']+=1
            else:
                counts['axes']+=1
            old = pred['cells'][k] if pred else None
            if old:
                loc = old['location']
                require(loc['table_id']==old_r['table_id'] and loc['page']==old_r['page'] and
                        loc['column']==old_r['columns'][k] and loc['row'] in range(*old_r['rows']) and
                        old_table['grid'][loc['row']][loc['column']][0]==old['raw'], ('old coordinate', k))
                require(all(old[a]==cell[a] for a in ('status','raw','amount','value','source_ref')), ('old value',k,y))
                counts['relocated_cells']+=int(loc!=coord)
                counts['same_amounts']+=int(is_amount)
            elif is_amount:
                counts['added_amounts']+=1
            if not old or (i in (h,len(z['grid'])-1) and j in (0,len(row)-1)):
                sample = dict(year=y,key=k,old=old,new=cell)
                if z.get('ocr_cell_evidence'):
                    sample['ocr_bbox'] = next(e['source_bbox'] for e in z['ocr_cell_evidence']
                                              if e['row']==i and e['column']==j)
                proof['samples'].append(sample)
            indices.append([w['id'],y,w['paths'][j],coord,row[j],cell['value'],k])
        ptab['rows'].append(dict(policy_year=y,attained_age=age,year_axis_raw=row[0],cells=cells))
    proof['cell_binding_sha256'] = sha(encode(indices))
    return region,proof


def link_empty_headers(reg,t,idx,physical,edits):
    for col in t['columns']:
        if col['evidence_refs']:
            continue
        key = col['column_key']
        r = t['regions'][0]
        z = physical[r['table_id']]
        j = r['columns'][key]
        cited = []
        for level,heading in enumerate(col['headers']):
            suffix = '' if level==len(col['headers'])-1 else f'-header{level}'
            name = f't{idx}-{key}{suffix}'
            evidence = reg['evidence'][name]
            ref = evidence['reference']
            require(ref['table_id']==r['table_id'] and ref['row'] in z['header_rows'] and
                    evidence['page']==z['page'] and evidence['source_ref']==t['source_ref'],name)
            cell = z['grid'][ref['row']][ref['column']]
            require(ref['column']<=j<ref['column']+cell[2] and
                    compact(evidence['quote'])==compact(cell[0])==compact(heading),name)
            cited.append(name)
        edits.append(dict(column=key,field='evidence_refs',before=[],after=cited))
        col['evidence_refs']=cited


def binding_proof(snapshot, reg, t):
    columns = {c['column_key']:c for c in t['columns']}
    plans = Counter(b['result_key'] for b in snapshot['benefit_registry']['bindings']
                    if b['product_id']==snapshot['product_id'])
    graph = {k:c['binding']['components'] for k,c in columns.items()}
    require(set(TopologicalSorter(graph).static_order())==set(columns), 'invalid dependencies')
    result = []
    for k,col in columns.items():
        b = col['binding']
        if b['kind']=='benefit_result':
            require(plans[b['result_key']]==1, (k,b['result_key'],plans[b['result_key']]))
        if b['kind']=='metric':
            require(b['path'][0] in ('row','conditions','guaranteed','non_guaranteed'), ('metric',k))
        if b['kind']=='unavailable':
            require(b['reason'], 'missing gap reason')
        refs = []
        for profile in reg['cash_scenarios'] + reg['addition_scenarios']:
            case = profile['reference_case']
            if identity(case) == identity(t):
                for field,value in case.items():
                    if field.endswith('_column') and value:
                        require(value in columns and columns[value]['value_type']=='amount', 'profile reference')
                        if value == k:
                            refs.append([profile['scenario_id'],field])
        result.append(dict(key=k,headers=col['headers'],category=col['category'],scenario=col['scenario'],
                           unit=col['unit'],timing=col['timing'],period=col['period'],profiles=refs,
                           binding={key:v for key,v in b.items() if v and key not in ('facts','published_display')},
                           binding_sha256=sha(encode(b))))
    return result


def original_test(snapshot, t, pt):
    from baoxian_api.full_illustration_runtime import render_tables
    def render(c):
        return render_tables(snapshot[FIR],snapshot,dict(conditions=c,rows=[]),mode='original',
                             table_key=t['table_key'],case_id=t['case_id'])['tables'][0]
    c = t['conditions']
    yes = render(c)
    require(yes['conditions_match'], ('case miss',identity(t)))
    for r,row in zip(yes['rows'],pt['rows'],strict=True):
        require(r['policy_year']==row['policy_year'] and r['year_axis_raw']==row['year_axis_raw'], 'year loss')
        for k,cell in row['cells'].items():
            require(all(r['cells'][k].get(f)==v for f,v in cell.items()), ('render mismatch',k))
    amount = next(k for k in ('annual_premium','single_premium','basic_amount') if k in c)
    no = render(dict(c,**{amount:str(Decimal(c[amount])*2)}))
    require(not no['conditions_match'] and all(cell['status']=='conditions_mismatch' for row in no['rows']
                                               for cell in row['cells'].values()), 'cross-case original')
    return dict(original_match=True, rows=len(yes['rows']), changed_dimension=amount, double_rejected=True)


def load_sources(pid,meta,check):
    from baoxian_api.independent_audit.compare import check_frozen
    from baoxian_api.independent_audit.picture_check import check_picture
    doc = meta['document_id']
    old_sha = meta['previous_registration_layout_sha256']
    old = next(p for p in [*REL.glob(f'citations/*/layouts/{pid}-{doc}-*.json'),*LINE.glob(f'{pid}-registered.json')]
               if sha(p.read_bytes())==old_sha)
    source = HAND / meta['file']
    witness = SAVED / (f'independent-audit-release-v2/{doc}.ref.json' if meta['mode']=='native'
                       else f'image-independent-v1/{doc}.witness.json')
    before,body,ref = read(old),source.read_bytes(),read(witness)
    verify = check_frozen if meta['mode']=='native' else check_picture
    result = verify(encode(ref),meta['reference_sha256'],body)
    require(result['status']=='pass' and result['counts']==meta['counts'], result.get('issues',[])[:1])
    layout = json.loads(body)
    require(sha(body)==meta['merged_sha256']==check['merged_sha256'] and
            old_sha == check['registration_sha256'] and
            before['source_sha256']==layout['source_sha256']==meta['source_sha256'], 'source mismatch')
    return before,layout,ref,dict(**meta,previous_file=old.relative_to(ROOT).as_posix(),
                                  merged_file=source.relative_to(ROOT).as_posix(),
                                  reference_file=witness.relative_to(ROOT).as_posix(),frozen_check=result['status'])


def build(snapshot,meta,check):
    pid = meta['product_id']
    prev,layout,ref,source = load_sources(pid,meta,check)
    previous = {t['table_id']:t for t in prev['tables']}
    base = snapshot[FIR]
    mod = deepcopy(base)
    reg = mod['registration']
    require(pid == reg['product_id'] and reg['sources']['brochure']['layout_sha256'] ==
            meta['previous_registration_layout_sha256'], 'wrong registration')
    report = dict(pid=pid, source=source, previous=check['registered']['issue_counts'],
                  tables=[],issues=[],limits=[LIMITS[pid]] if pid in LIMITS else [],
                  retained_pending=reg['pending'],baseline='release-03',engine=ENGINE)
    counts = Counter()
    tables = reg['tables']
    links = any(not c['evidence_refs'] for t in tables for c in t['columns'])
    patch = dict(pid=pid, source=meta['source_sha256'], manifest=PIN,links=links,
                 layouts=[meta['previous_registration_layout_sha256'],meta['merged_sha256']],
                 before=projection_id(base,links),tables=[],published_tables=mod['published_tables'])
    pairs = pair_regions(reg,previous,layout,ref)
    for index,(t,pt) in enumerate(zip(tables,mod['published_tables'],strict=True)):
        old_t = base['registration']['tables'][index]
        old_pt = base['published_tables'][index]
        require(identity(t)==identity(pt) and t['source_ref']=='brochure', 'case mismatch')
        edits = []
        c = t['conditions']
        if c.get('payment_mode')=='single' and c.get('payment_years')==1:
            # render_tables normalizes a single premium to payment_years=0 for case matching.
            edits.append(dict(field='payment_years',before=1,after=0))
            c['payment_years'] = 0
            counts['single_changes']+=1
        pt['rows'] = []
        t['regions'] = []
        proof = dict(table_key=t['table_key'],case_id=t['case_id'],conditions=c,edits=edits,regions=[])
        for idx,r,w,z in pairs:
            if idx!=index:
                continue
            region,item = rebuild_region(t,r,w,z,previous[r['table_id']] if r else None,pt,old_pt,counts,edits)
            t['regions'].append(region)
            proof['regions'].append(item)
        years = [row['policy_year'] for row in pt['rows']]
        require(years==sorted(set(years)) and set(years)>={r['policy_year'] for r in old_pt['rows']}, 'year loss')
        link_empty_headers(reg,t,index,{z['table_id']:z for z in layout['tables']},edits)
        proof['bindings'] = binding_proof(snapshot,reg,t)
        changes = {}
        for col,oldcol in zip(t['columns'],old_t['columns'],strict=True):
            delta={k:col[k] for k in ('headers','scenario','category','evidence_refs') if col[k]!=oldcol[k]}
            if delta:
                changes[col['column_key']]=delta
                counts['header_links' if 'evidence_refs' in delta else 'column_changes']+=1
        patch['tables'].append(dict(table_key=t['table_key'],case_id=t['case_id'],regions=t['regions'],
                                    conditions={k:v for k,v in c.items() if old_t['conditions'][k]!=v},columns=changes))
        report['tables'].append(proof)
    counts.update(tables=len(tables),regions=len(pairs),columns=sum(len(t['columns']) for t in tables),
                  rows=sum(len(p['rows']) for p in mod['published_tables']))
    require(counts['amounts']==meta['counts'].get('source_numbers',meta['counts'].get('amounts')), counts)
    require(counts['same_amounts']+counts['added_amounts']==counts['amounts'],counts)
    patch['after']=projection_id(mod,links)
    name = OUT / f'{pid}.map.json.gz'
    tmp = name.with_suffix('.tmp')
    tmp.write_bytes(gzip.compress(encode(patch),mtime=0))
    tmp.replace(name)
    candidate = {**snapshot, FIR:deepcopy(base)}
    apply(pid,candidate)
    apply(pid,candidate)
    require(candidate[FIR]==mod, 'patch roundtrip or scope error')
    for t,pt,proof in zip(tables,mod['published_tables'],report['tables'],strict=True):
        proof['test']=original_test(candidate,t,pt)
    report.update(counts=dict(counts),before=patch['before'],after=patch['after'],map_sha256=sha(name.read_bytes()))
    return report


def summarize(report):
    pid = report['pid']
    c = Counter(report['counts'])
    risk = report['previous']
    origin = ('年度表未分类' if 'unclassified_year_table' in risk else '表区未唯一定位' if 'missing_or_ambiguous_region' in risk
              else '图片坐标及条件' if 'geometry' in risk else '案例条件' if 'facts' in risk
              else '表区边界' if 'boundaries' in risk else '旧布局已通过')
    impact = [f"已登记的 {c['same_amounts']} 个金额全部相同"]
    if c['added_rows']:
        impact.append(f"补入漏登续表 {c['added_rows']} 行、{c['added_amounts']} 个金额")
    if c['single_changes']:
        impact.append('趸交按引擎同案匹配规则由1改为0，恢复原格匹配')
    if c['column_changes']:
        impact.append(f"按实物表头修正 {c['column_changes']} 列层级或保证属性")
    if c['header_links']:
        impact.append(f"按合并表头跨度补齐 {c['header_links']} 列的既有证据引用")
    if c['relocated_cells']:
        impact.append(f"重定位 {c['relocated_cells']} 格（含轴）")
    if c['markers']:
        impact.append(f"保留 {c['markers']} 个非金额标记")
    report['previous_issue']=origin
    report['independent_mapping'] = ('旧登记漏行' if c['added_rows'] else '旧登记趸交条件未命中' if c['single_changes']
                                      else '原格金额与案例均独立匹配，列属性已修订' if c['column_changes']
                                      else '旧登记独立匹配原格及案例')
    report['status']='pending' if report['issues'] else 'changed' if report['before']!=report['after'] else 'verified'
    report['summary']=origin+'。'+'，'.join(impact)+'。'
    if report['limits']:
        report['summary']+=''.join(report['limits'])


def main():
    sys.dont_write_bytecode = True
    sys.path.insert(0,str(ROOT/'apps/illustration-review'))
    sys.path.insert(0,str(RUN/'illustration-review'/ENGINE))
    import baoxian_api
    baoxian_api.__path__.append(str(ROOT/'apps/backend-python/baoxian_api'))
    OUT.mkdir(parents=True,exist_ok=True)
    require(sha((HAND/'manifest.json').read_bytes())==PIN,'wrong handoff')
    man = read(HAND/'manifest.json')
    require(sha((REL/'seal.json').read_bytes())==man['baseline']['sha256'],'wrong release')
    seals = read(REL/'seal.json')
    meta = {p['product_id']:p for p in man['products']}
    checks = {p['id']:p for p in read(LINE/'brochure-checks.json')['products']}
    cli = [int(i) for i in sys.argv[1:] if i.isdigit()]
    ids = cli or list(dict.fromkeys([*PRIORITY,*meta]))
    clear = lambda: None
    if '--fast' in sys.argv:
        import baoxian_api.illustration_tools
        from replay_run import install_cache
        clear = install_cache()
    summary = []
    totals = Counter()
    for pid in ids:
        key = f'published/{pid}.json.gz'
        with (REL/key).open('rb') as f:
            import hashlib
            require(hashlib.file_digest(f,'sha256').hexdigest()==seals[key],key)
        with gzip.open(REL/key,'rb') as f:
            data = json.load(f)
        report = build(data['snapshot'],meta[pid],checks[pid])
        if '--test' in sys.argv:
            from brochure_trial import replay
            for k in ('coefficient_artifacts','coefficient_artifact_issues'):
                if k in data['snapshot']:
                    data['snapshot'][k] = {int(n):v for n,v in data['snapshot'][k].items()}
            replay(data,report,apply)
            clear()
        summarize(report)
        dump(OUT/f'{pid}.json',report)
        summary.append({k:report[k] for k in ('pid','status','summary','counts','issues','independent_mapping')})
        totals.update(report['counts'])
        print(pid,report['status'],report['summary'],report['issues'][:1],flush=True)
        del data,report
        gc.collect()
    if not cli:
        require(len(ids)==31 and totals['amounts']==9578,totals)
        dump(OUT/'summary.json',dict(manifest=PIN,counts=dict(totals),products=summary,
             self_test='--test' in sys.argv,cached='--fast' in sys.argv,scope='旧快照表格与最新合并说明书原格对账。未改变数值资产、引文、公式及生产。'))
        print(dict(totals))


if __name__=='__main__':
    main()


