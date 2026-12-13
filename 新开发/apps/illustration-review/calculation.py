"""One request/response contract for registered snapshots and reviewed rule modules."""
from collections import defaultdict
from functools import lru_cache
import json
import logging
from time import perf_counter
from threading import Lock

# Exact source designations only. Surrender, extra accident cover and estimated columns
# must never silently stand in for an ordinary year-end benefit.
METRICS = {
    'premium': {'保险费','年交保险费','年度保险费','当年保险费','当年保险费(年初)','当年度保险费','当年度保险费(年初)','各年度保险费'},
    'cumulative_premium': {'累计保险费','累计保险费(年初)','累计已交保险费'},
    'cash_value': {'现金价值','现金价值(年末)','现金价值(退保金)','退保金(现金价值)','当年度末现金价值','当年度末现金价值(不含当年度末生存给付)'},
    'death_benefit': {'当年度末身故给付','当年度末身故或者全残给付','身故保险金','身故给付','身故保险金(年末)','身故或全残保险金','身故或身体全残保险金(年末)'},
    'surrender': {'当年度末退保金','退保金(现金价值)','现金价值(退保金)'},
}


def column_bindings(table):
    groups = defaultdict(list)
    for i, col in enumerate(table['columns']):
        if col['category'] != 'guaranteed' or not col.get('evidence_refs'):
            continue
        for key, labels in METRICS.items():
            if col['headers'][-1] in labels:
                groups[key].append(i)
    return {key: ids[0] for key, ids in groups.items() if len(ids)==1}


def split_request(data):
    if 'conditions' in data and (not isinstance(data['conditions'],dict) or set(data)-{'conditions','years','metrics'}):
        raise ValueError('请将投保条件放在同一组。')
    args=data.get('conditions',{k:v for k,v in data.items() if k not in ('years','metrics')})
    years=data.get('years')
    metrics=data.get('metrics')
    if (not isinstance(years,list) or not 1<=len(years)<=100 or
            any(type(y) is not int or not 0<=y<=200 for y in years)):
        raise ValueError('请指定有效保单年度。')
    if metrics is not None and (not isinstance(metrics,list) or not metrics or
            any(not isinstance(k,str) or k not in {*METRICS,'benefit','cumulative_benefit'} for k in metrics)):
        raise ValueError('请选择支持的年度指标。')
    return args,list(dict.fromkeys(years)),list(dict.fromkeys(metrics)) if metrics else None


def project_years(pid,case,years,metrics,bindings):
    table=case['tables'][0]
    by_year={row['year']:row for row in table['rows']}
    if any(y not in by_year for y in years):
        raise ValueError('所选年度不在该情景的已披露范围。')
    cols=table['columns']
    keys=metrics or list(bindings)
    rows, sources, gaps=[],{},[]
    for year in years:
        row={'year':year}
        for key in keys:
            row[key]=None
            pos=bindings.get(key)
            if pos is None or pos>=len(cols):
                gaps.append(dict(year=year,metric=key,reason='无唯一同版指标绑定'))
                continue
            col=cols[pos]
            cell=by_year[year]['cells'][pos]
            if not cell.get('gap'):
                row[key]=cell.get('amount',cell.get('calculation',{}).get('amount'))
            if row[key] is None:
                gaps.append(dict(year=year,metric=key,reason=cell.get('reason') or '该年度未披露或不适用'))
            sources[key]=dict(column=col['label'],unit=col['unit'],refs=col['evidence_refs'])
        rows.append(row)
    count=sum(r[k] is not None for r in rows for k in keys)
    status='unavailable' if not count else 'partial' if gaps else 'ok'
    return dict(product_id=pid,years=years,metrics=keys,rows=rows,status=status,missing=[],gaps=gaps,
                sources=sources,conditions=case['conditions'])


def evidence_page(pid, rules, formula_id=None, offset=0, limit=10, page=None, detail=False):
    if offset<0 or not 1<=limit<=20 or (page is not None and page<1):
        raise ValueError('请检查页号与分页范围。')
    filtered=[r for r in rules if formula_id is None or r['formula_id']==formula_id]
    if formula_id is not None and not filtered:
        raise ValueError('本版无该公式，请先查看公式目录。')
    if formula_id is None and not detail:
        entries=[dict(formula_id=r['formula_id'],document_id=r.get('document_id'),title=r.get('title'),
                      page_count=len(r.get('pages',[])),citation_count=len(r.get('citations',[]))) for r in filtered]
        key='formulas'
    elif formula_id is not None:
        rule=filtered[0]
        cites=rule.get('citations',[])
        pages=rule.get('pages',[])
        entries=[]
        for i in range(max(len(pages),len(cites))):
            source=pages[i] if i<len(pages) else {}
            citation=cites[i] if i<len(cites) else {}
            n=source.get('page_number') or citation.get('page_number') or citation.get('page')
            if page is None or n==page:
                entries.append(dict(page=n,source=source,citation=citation))
        key='references'
    else:
        entries=filtered
        key='formulas'
    end=offset+limit
    result=dict(product_id=pid,total=len(entries),offset=offset,next_offset=end if end<len(entries) else None)
    result[key]=entries[offset:end]
    if formula_id is not None:
        result.update(formula_id=formula_id,title=rule.get('title'),document_id=rule.get('document_id'))
        result['formulas']=[dict(rule,pages=[e['source'] for e in result[key]],citations=[e['citation'] for e in result[key]])]
    return result


def table_page(trial, table_index=0, offset=0, limit=10):
    if any(type(x) is not int for x in (table_index,offset,limit)) or min(table_index,offset)<0 or not 1<=limit<=30:
        raise ValueError('每页可查 1 至 30 行，表号和行号从 0 开始。')
    case=trial['case']
    tables=case['tables']
    view={k:v for k,v in trial.items() if k not in ('case','trace')}
    view.update(table_count=len(tables),pending=case.get('pending'),guarantee_status=case.get('guarantee_status'),
                display_status=case.get('publication_status'),curve=case.get('curve'))
    if not tables:return view
    if table_index>=len(tables):raise ValueError(f'表号须在 0 至 {len(tables)-1} 范围内。')
    table=tables[table_index]
    rows=table['rows']
    if offset and offset>=len(rows):raise ValueError('起始行超出本表范围。')
    end=offset+limit
    return dict(view,table={k:v for k,v in table.items() if k!='rows'},total_rows=len(rows),offset=offset,
                next_offset=end if end<len(rows) else None,rows=rows[offset:end])


class Calculation:
    def __init__(self, registrations, calculators):
        self.registrations=registrations
        self.providers={int(k):calculators[record['calculator']] for k,record in registrations.items()}
        self.locks={pid:Lock() for pid in self.providers}
        self._trial=lru_cache(maxsize=8)(self._compute)
        self._options=lru_cache(maxsize=16)(self._load_options)
        self._rules=lru_cache(maxsize=8)(self._load_rules)

    def _load_options(self,pid):
        return self.providers[pid].options(pid)

    def _compute(self,pid,payload):
        start=perf_counter()
        result=self.providers[pid].trial(pid,json.loads(payload))
        logging.getLogger('uvicorn.error').info('computed pid=%s ms=%.1f stages=%s',pid,(perf_counter()-start)*1000,
                                               result.get('trace',{}).get('elapsedMs',{}))
        return result

    def _load_rules(self,pid):
        provider=self.providers[pid]
        if hasattr(provider,'rules'):
            return provider.rules(pid)
        opts=self._options(pid)
        example=opts.get('example') or opts['examples'][0]
        case=self.trial(pid,example)['case']
        return [dict(formula_id=i,document_id=r.get('document_id'),title=r.get('quote') or k,
                     pages=[dict(page_number=r.get('page'),document_id=r.get('document_id'))],
                     citations=[r]) for i,(k,r) in enumerate(case['evidence'].items(),1)]

    def trial(self,pid,data):
        return self._trial(pid,json.dumps(data,sort_keys=True,ensure_ascii=False,allow_nan=False,separators=(',',':')))

    def request(self,pid,action,data=None):
        start=perf_counter()
        provider=self.providers[pid]
        with self.locks[pid]:
            acquired=perf_counter()
            try:
                if action=='options':return self._options(pid)
                if action=='term':return provider.term(pid,data)
                if action=='evidence':return evidence_page(pid,self._rules(pid),**data)
                if action in ('benefits','requirements'):
                    if not hasattr(provider,'benefits'):
                        return dict(product_id=pid,status='not_bound',groups=[],available_group_keys=[])
                    return provider.benefits(pid,action,data)
                if action=='page':
                    if not isinstance(data.get('conditions'),dict) or set(data)-{'conditions','table_index','offset','limit'}:
                        raise ValueError('请按投保条件查询表格。')
                    return table_page(self.trial(pid,data['conditions']),data.get('table_index',0),
                                      data.get('offset',0),data.get('limit',10))
                if action in ('trial','full'):return self.trial(pid,data)
                if action=='years':
                    args,years,metrics=split_request(data)
                    if hasattr(provider,'years'):
                        return provider.years(pid,args,years,metrics)
                    case=self.trial(pid,args)['case']
                    return project_years(pid,case,years,metrics,self.registrations[str(pid)]['bindings'])
                if action=='premium':
                    if hasattr(provider,'premium'):return provider.premium(pid,data)
                    trial=self.trial(pid,data)
                    c=trial['case']['conditions']
                    return dict(product_id=pid,status='ok',basic_amount=c['basic_amount'],
                                premium=c.get('annual_premium',c.get('single_premium')),
                                conditions=c,term=trial.get('term'))
                raise ValueError('未提供此服务。')
            finally:
                logging.getLogger('uvicorn.error').info('calculation pid=%s action=%s queue_ms=%.1f compute_ms=%.1f',
                    pid,action,(acquired-start)*1000,(perf_counter()-acquired)*1000)


def routing(root, products, *, preview=False):
    """Bind metrics once against the confirmed same-edition columns, not on each request."""
    result={}
    for pid,item in products.items():
        calculator='ordinary' if preview else 'participating' if 'module' in item else 'snapshot'
        route=dict(calculator=calculator,benefits='requires_binding' if calculator=='snapshot' else 'not_offered')
        if calculator!='snapshot':
            scenes=json.loads((root/'data'/(pid+'.json')).read_bytes())['scenarios']
            mappings=[column_bindings(s['tables'][0]) for s in scenes]
            route['bindings']={k:i for k,i in mappings[0].items() if all(m.get(k)==i for m in mappings)}
        result[pid]=route
    return result
