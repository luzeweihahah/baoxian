"""Opt-in, process-local #167 illustration basis for proven brochure cases.

Rebuild with fix167_check.py. Only the full illustration path can consume
these case proofs. Standalone quotes and new conditions remain unmodified.
"""
from contextvars import ContextVar
from decimal import Decimal, ROUND_CEILING
from functools import wraps
from importlib import import_module
import json
from pathlib import Path

OUT = Path(__file__).resolve().parents[2]/'.runtime/review-refresh-31/fix167'
ACTIVE = ContextVar('review_167_case',default=None)


def _select(proof,snapshot,conditions):
    if not isinstance(snapshot,dict) or snapshot.get('edition')!=proof['edition']:
        return None
    reg=snapshot['full_illustration_registration']['registration']
    if reg['sources']['brochure']['layout_sha256']!=proof['layout_sha256']:
        return None
    for group,digest in proof['numeric_projection'].items():
        assets=snapshot[group]
        if len(assets)!=1 or assets[0].get('verified_mapping',{}).get('projection',{}).get('sha256')!=digest:
            return None
    c=conditions
    if (c.scenario!='survival' or c.exit_year is not None or c.exit_timing!='year_end'
            or c.basic_amount is not None or c.table_key or c.bonus_amount is not None
            or c.paid_up_addition_amount is not None or c.care_max_years is not None):
        return None
    amount=c.single_premium if c.is_single else c.annual_premium
    matches=[]
    for item in proof['cases']:
        f=item['request']
        if (c.is_single==('single_premium' in f) and c.age==f['age'] and c.sex==f['sex']
                and (c.is_single or c.payment_years==f['payment_years'])
                and c.coverage_years in (None,f['coverage_years']) and c.scenario_axes==f['scenario_axes']
                and amount==Decimal(f.get('single_premium',f.get('annual_premium')))):
            matches.append(item)
    if len(matches)!=1:
        return None
    case=matches[0]
    tables=[t for t in reg['tables'] if t['case_id']==case['id']]
    if not tables or any(t['conditions']!=case['conditions'] for t in tables):
        return None
    return case


def install():
    """After evidence.install(), before the first isolated candidate trial."""
    import live
    from baoxian_api import illustration_tools as tools
    core=import_module('baoxian_api.illustration')
    if getattr(tools.illustration,'_case167_verified',False):
        return
    proof=json.loads((OUT/'cases.json').read_bytes())
    quote=core.resolve_rate
    engine=tools.illustration
    finish=live.finish_trial

    @wraps(quote)
    def scoped_quote(product_id,rates,coords,premium,basic):
        ordinary=quote(product_id,rates,coords,premium,basic)
        scope=ACTIVE.get()
        if scope is None or product_id!=167 or scope[0] is not rates or basic is not None:
            return ordinary
        case=scope[1]
        paid,exact,src,issue,missing=ordinary
        if (issue or missing or not src or exact!=Decimal(case['rate_basis'])
                or Decimal(src['rate'])!=Decimal(case['rate']) or src['measure']['basis']!=1000
                or src['measure']['quantity']!='sum_assured'):
            return ordinary
        # The mode is tested only inside the observed domain. Its candidate
        # must equal the unique integral basis independently implied by both
        # benefits and all cash-value coordinates for this exact request.
        integer=exact.to_integral_value(rounding=ROUND_CEILING)
        if integer!=Decimal(case['verified_basis']):
            return ordinary
        evidence=dict(case=case['id'],pages=case['pages'],rate_basis=str(exact),
                      demonstration_basis=str(integer),layout_sha256=proof['layout_sha256'])
        return paid,integer,dict(src,brochure_case_basis=evidence),issue,missing

    @wraps(engine)
    def scoped_illustration(product_id,snapshot,conditions,*args,**kwargs):
        case=_select(proof,snapshot,conditions) if product_id==167 and kwargs.get('exact_only') else None
        token=ACTIVE.set((snapshot['rates'],case) if case else None)
        try:
            return engine(product_id,snapshot,conditions,*args,**kwargs)
        finally:
            ACTIVE.reset(token)

    @wraps(finish)
    def scoped_finish(pid,case,data,frozen,raw,result,factor):
        finish(pid,case,data,frozen,raw,result,factor)
        marker=((raw.get('rate_source') or {}).get('brochure_case_basis') if pid==167 else None)
        if marker:
            case['brochure_case_basis']=marker
            note=(f"本次与说明书示例 {marker['case'].split('-')[-1]} 投保条件及保费相同。"
                  f"费率换算基本保额为 {marker['rate_basis']} 元，本示例按年金、满期金和现金价值共同核验的"
                  f"整数基本保额 {marker['demonstration_basis']} 元演示。其他保费不沿用示例取整，实际以保险单为准。")
            for t in case['tables']:
                t['footnote_text'].append(dict(text=note,page=marker['pages'][0],source_ref='brochure'))

    scoped_illustration._case167_verified=True
    core.resolve_rate=scoped_quote
    tools.illustration=scoped_illustration
    live.finish_trial=scoped_finish

