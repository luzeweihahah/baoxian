"""Summarize verified projections and probe term collisions and year offsets."""
from collections import Counter
from decimal import Decimal
import sys
if __package__:
    from . import numeric as n
else:
    import numeric as n


def year_test():
    report=n.read(n.OUT/'162.json')
    x=n.snapshot(162)
    n.apply(162,x)
    doc=n.read(n.ROOT/report['brochure']['path'])
    lookup={k:(v,pos) for k,v,_,pos in n.positions(162,True,x['cash_values'][0],{}) if k}
    reg=x['full_illustration_registration']['registration']
    cases=[]
    tables=[t for t in doc['tables'] if '退保金' in str(t['grid'][0])]
    for table,definition in zip(tables,reg['tables'],strict=True):
        c=definition['conditions']
        col=next(j for j,v in enumerate(table['grid'][0]) if '现金价值' in str(v))
        checks=[]
        for row in table['grid'][2:]:
            year,age=map(int,row[0][0].split('/'))
            n.check(age==c['age']+year-1,c,year,age)
            printed=n.amount(row[col][0])
            term=0 if c['payment_mode']=='single' else c['payment_years']
            key=('cash',c['age'],c['sex'],term,year-1,c['term_age'],c['annuity_first']=='after_cooling_off')
            value,pos=lookup[key]
            scaled=value*Decimal(c['basic_amount'])/1000
            n.check(abs(scaled-printed)<=Decimal('0.5'),key,printed,scaled)
            checks.append([year,str(printed),str(scaled),pos])
        cases.append(dict(case=definition['case_id'],page=table['page'],conditions=c,column=col,checks=checks))
    n.check(cases,'no cases')
    return cases


def collision():
    sys.path.insert(0,str(n.ENGINE))
    from baoxian_api.illustration import Conditions
    from baoxian_api.numeric_illustration import cash_table_values
    sys.path.pop(0)
    x=n.snapshot(415)
    n.apply(415,x)
    groups={}
    for s in x['cash_values'][0]['result']['segments']:
        c=s['conditions']
        key=c['age'],c['sex'],c['payment_years'],c['coverage_years']
        groups.setdefault(key,set()).add(c['payment_term_kind'])
    source={k:v for k,v,*_ in n.positions(415,True,x['cash_values'][0],{}) if k}
    result=[]
    for (age,gender,term,duration),kinds in groups.items():
        if len(kinds)<2:
            continue
        for kind in sorted(kinds):
            c=Conditions(age=age,sex=gender,payment_years=term,coverage_years=duration,annual_premium=1000)
            c._scenario_numeric={'cash_values':{'payment_term_kind':kind}}
            out=cash_table_values(415,x['cash_values'],c,range(1,duration+1))
            selected=next(s for s in x['cash_values'][0]['result']['segments'] if s['id']==out['source']['segment'])
            n.check(selected['conditions']['payment_term_kind']==kind,age,gender,term,kind)
            rows=out['rows']
            n.check(len(rows)==duration,age,gender,kind)
            for row in rows:
                y=row['source_year']
                n.check(Decimal(row['cash_value'])==source['cash',age,gender,term,y,kind],kind,y)
            result.append([age,gender,term,kind,duration,rows[0]['cash_value'],rows[-1]['cash_value']])
    n.check(result,'no collision exercised')
    return result


def main():
    catalog={p['id']:p['documents'] for p in n.read(n.BATCH/'catalog.json')['products']}
    archives=n.read(n.BATCH/'files.sha256.json')
    direct=[]
    year_cases=year_test()
    overlaps=collision()
    total=Counter()
    products=[]
    for item in n.read(n.HAND/'manifest.json')['products']:
        i=item['product_id']
        report=n.read(n.OUT/f'{i}.json')
        stats=Counter()
        for group,doc in report['documents'].items():
            t=doc['totals']
            n.check(not t.get('old_only') and not t.get('different'),i)
            n.check(not t.get('outside_nonpadding'),i,'check excluded nonzero or in-range #363 values')
            n.check(t['source_readable']+t.get('source_hash',0)==t['shared']+sum(v for k,v in t.items() if k.startswith('source_only_')),i)
            stats['originals']+=1
            stats['source_readable']+=t['source_readable']
            stats['shared_readable']+=t['shared']-t.get('source_hash',0)
            stats['source_hash']+=t.get('source_hash',0)
            stats['source_blank']+=t.get('source_blank',0)
            for aid,r in doc['references'].items():
                stats['assets']+=1
                p=doc['projections'][aid]
                a=doc['assets'][aid]
                n.check(n.sha(n.ROOT/p['path'])==p['sha256'],i,aid)
                n.check(p['cells']==a['readable']+a.get('hash',0)==a['same'],i,aid)
                stats['v2_readable']+=a['readable']
                stats['v2_blank']+=a.get('blank',0)
                stats['v2_missing']+=a.get('missing',0)
                d=next(v for v in catalog[i].values() if v['id']==doc['source']['document_id'])
                for path in d['revisions']:
                    if archives[path]['sha256']==r['old']['layout_sha256']:
                        match=n.proof(n.BATCH/path,archives[path]['sha256'])
                        direct.append(dict(pid=i,artifact=aid,matched=match,selected=doc['source']['revision']))
                        stats['any_retained_revision']+=1
                        break
                stats['direct_revision']+=int(r['old']['layout_sha256']==doc['source']['revision']['sha256'])
                stats['payload_changed']+=int(r['old']['payload_sha256']!=r['new']['payload_sha256'])
                stats['layout_changed']+=int(r['old']['layout_sha256']!=r['new']['layout_sha256'])
        impact=report.get('impact',{})
        stats['restored']=impact.get('added',0)
        stats['new_tests']=len(impact.get('probes',[]))
        stats['unique_before']=stats['shared_readable']-stats['restored']
        stats['source_only']=stats['source_readable']-stats['shared_readable']
        stats['duplicates']=stats['v2_readable']-stats['shared_readable']
        total.update(stats)
        products.append(dict(pid=i,status=report['status'],stats=stats,notes=report['issues']))
    n.check(len(products)==31 and total['assets']==72 and total['originals']==62,'cohort')
    counts=Counter(v['status'] for v in products)
    coeff=n.read(n.OUT/'114.json')['coefficient']['counts']
    out=dict(coefficient_114=coeff,direct_matches=direct,totals=total,status=counts,products=products,year_cases=year_cases,same_term_comparison=overlaps)
    (n.OUT/'summary.json').write_bytes(n.dump(out))
    lines=['# 31 款数值资产离线复核','',
           f"按同版原件核对 {total['originals']} 份费率及现价来源、{total['assets']} 份资产。旧版已接入的 {total['unique_before']:,} 个可读原格未发现金额差异。新增 {total['restored']} 格均为已登记费率条件下的现价。保留原件井号 {total['source_hash']} 格。",
           f"修订中 {total['source_readable']:,} 个可读原格，重接后使用 {total['shared_readable']:,} 个，另有 {total['source_only']:,} 个未用于当前切片。多版本重复映射 {total['duplicates']:,} 格，按业务键去重。空白和缺位单列，不生成报价。",'',
           f"旧输入摘要直接匹配任一留存修订 {total['any_retained_revision']} 份，直接匹配所选最终修订 {total['direct_revision']} 份。差别来自 #217 费率原登记 v1，本次按结构证据选取 v2。其余映射通过业务键和单位核对。具体文件见 summary.json 的 direct_matches。",'',
           f"#114 条款第9页满期系数另核 {coeff['value']} 个无量纲值和 {coeff['blank']} 个空白，原有系数资产及引用保持不变。见 114.json 的 coefficient。",'',
           '## 实质变化与例证','',
           '下表按每千元年交保费复验。另用 2,375 元年交保费逐年复验。详见各产品 impact.probes。','',
           '|产品|投保条件|补入年度|补入首年现价（元）|','|---|---|---|---:|']
    for i in (315,415):
        data=n.read(n.OUT/f'{i}.json')
        probes=[p for p in data['impact']['probes'] if p['premium']==1000]
        for p in (probes[0],probes[-1]):
            label='男' if p['sex']=='male' else '女'
            term='交至18岁' if p['axis']=='to_age18' else f"{p['pay']}年交，保{p['axis']}年"
            lines.append(f"|{i}|{label}{p['age']}岁，{term}|{p['restored'][0]}–{p['restored'][1]}|{p['first_amount']}|")
    lines += ['',f"候选引擎原额及变额共 {total['new_tests']} 项。#415 另有 {len(overlaps)} 项同年龄、同交费年数而交费类型不同的交叉检查。#162 对照最新说明书 {len(year_cases)} 个案例的 {sum(len(c['checks']) for c in year_cases)} 个现价金额，原列 0 对应演示第 1 年，误差不超过原表整数显示的半个单位。未替换条款引文、演示登记或线上版本。",'',
              '## 逐款统计','','|编号|资产|旧已接原格|补齐|未接原格|井号|状态|','|---:|---:|---:|---:|---:|---:|---|']
    for r in products:
        s=r['stats']
        lines.append(f"|{r['pid']}|{s['assets']}|{s['unique_before']}|{s['restored']}|{s['source_only']}|{s['source_hash']}|{r['status']}|")
    lines+=['','## 复跑与证据','','在新开发目录下执行，第一条也支持末尾追加产品编号，第二条在全量完成后执行。','',
            '    .venv-python/Scripts/python.exe -B -X utf8 scripts/review_refresh/numeric.py',
            '    .venv-python/Scripts/python.exe -B -X utf8 scripts/review_refresh/numeric_summary.py','',
            '各编号 JSON 保存 source、samples、references 新旧引用和 projections。每份 map.json.gz 是按原件顺序压缩的映射，依次记录 v2 段、区、行、列下标组成的地址，业务键，来源位置，十进制金额或井号。业务键首五项为角色、年龄、性别、交费年数、年度，其余为产品特有轴。趸交年数为 0。布局来源按页、表下标、行、列定位。逐行修订按页、解压行号、行、列定位，行号从 1 起。宽表按页、行、列定位。页号从 1 起，数组下标从 0 起。具体适配见 numeric_source.py。',
            '映射随数值资产 verified_mapping 接入。等价格继续使用现有 v2 坐标和精度。#315、#415 的现价依据留存物理网格重新构建并逐格核对修订。storage_after 为候选逻辑键，未上传对象。#20 的旧副本只通过同版同表完整资产补足核对条件，不改变引擎选取范围。#363 未接入的原件格已检查为年龄与年度之和大于 105 的零值，不能据此推定保障终止。仅验证数值影响，其他演示限制见逐款 issues。']
    (n.OUT/'README.md').write_text('\n'.join(lines)+'\n',encoding='utf8')
    print(total,counts)


if __name__=='__main__':
    main()
