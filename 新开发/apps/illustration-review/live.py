"""Read-only bridge to the reviewed illustration engine and isolated releases."""
import asyncio
import logging
from time import perf_counter
from functools import lru_cache
import os
import re
import sys
from urllib.parse import quote

from dividend_curve import SUPPORTED, estimate
from build import OUTPUT, PRODUCTS, format_case, SEALED
from evidence_policy import canonical_yuan, resolve_term
from paired import PAIR, RIDER_RELATIONSHIPS, combine, paired_cash_display, paired_documents


PINNED_ENGINE = '7391c75630e41488b38e5fb4b30a3155ee33d418'
ENGINE = OUTPUT / f'engine-{PINNED_ENGINE}'
if SEALED:
    from registered_snapshot import unpack as published_data
else:
    published_data = None

# Each tuple pins the storage namespace, release and reviewed table registration.
TARGETS = {
    16: ('full16_data_a_20261211b', 1, 1),
    17: ('full17_data_a_20261211a', 1, 3),
    20: ('illustration_shard3_20261211', 70, 55),
    23: ('illustration_shard3_20261211', 62, 45),
    112: ('full112_data_a_20261211a', 2, 9),
    114: ('exact_compose_b114_coef_v1', 1, 1),
    115: ('illustration_shard3_20261211', 71, 56),
    122: ('exact_compose_b122_v1', 4, 2),
    162: ('full162_data_a_20261211a', 1, 1),
    163: ('exact_compose_b163_v1', 1, 1),
    164: ('illustration_shard3_20261211', 56, 40),
    165: ('full165_data_a_20261211b', 1, 1),
    167: ('exact_compose_b167_v1', 1, 1),
    213: ('full213_data_a_20261211a', 1, 1),
    214: ('exact_compose_b214_v1', 1, 3),
    215: ('illustration_shard3_20261211', 64, 48),
    217: ('illustration_shard3_20261211', 73, 59),
    220: ('exact_compose_b220_v2', 1, 1),
    262: ('full262_data_a_20261211a', 2, 1),
    264: ('exact_compose_b264_v1', 1, 2),
    265: ('illustration_shard3_20261211', 61, 44),
    268: ('exact_compose_b268_v1', 1, 2),
    315: ('illustration_shard3_20261211', 54, 60),
    316: ('full316_data_a_20261211b', 1, 1),
    317: ('exact_compose_b317_v3', 1, 1),
    360: ('full360_axes_data_a_20261211a', 2, 1),
    363: ('illustration_shard3_20261211', 65, 49),
    364: ('full364_axes_data_a_20261211a', 1, 1),
    411: ('exact_compose_b411_v1', 1, 1),
    412: ('illustration_shard3_20261211', 52, 61),
    415: ('exact_compose_b415_v2', 1, 1),
}
if SEALED:
    from registered_snapshot import products
    TARGETS = {int(k):(rec['schema'],rec['release'],rec['registration'])
               for k,rec in products.items() if 'review_registration_sha256' in rec}
else:
    assert TARGETS.keys() == PRODUCTS.keys()


class TrialUnavailable(Exception):
    pass


if ENGINE.is_dir():
    sys.path.insert(0, str(ENGINE))


def connection(product_id):
    if published_data is not None:
        raise TrialUnavailable('生产环境禁止连接验收库。')
    if not ENGINE.is_dir():
        raise TrialUnavailable('本地试算引擎尚未启动。')
    database_secret = os.environ.get('ILLUSTRATION_REVIEW_MYSQL_PASSWORD')
    storage_user = os.environ.get('ILLUSTRATION_REVIEW_MINIO_USER')
    storage_secret = os.environ.get('ILLUSTRATION_REVIEW_MINIO_PASSWORD')
    if not (database_secret and storage_user and storage_secret):
        raise TrialUnavailable('隔离试算连接未配置。')

    from baoxian_api.documents import DocumentService
    from baoxian_api.full_illustration_publication import FullIllustrationPublication
    from baoxian_api.storage import MinioStorage

    class ReadOnlyStorage(MinioStorage):
        async def _ensure_bucket(self):
            # MinIO GET reports a missing bucket without creating it.
            pass

        async def put(self, *args, **kwargs):
            raise RuntimeError('Read-only illustration review')

        async def _put_conditionally(self, *args, **kwargs):
            raise RuntimeError('Read-only illustration review')

    class ReadOnlyDocuments(DocumentService):
        def _query(self, database, sql, args):
            with database._connect() as db, db.cursor() as cursor:
                cursor.execute('START TRANSACTION READ ONLY')
                cursor.execute(sql, args)
                return cursor.fetchall()

    schema, _, _ = TARGETS[product_id]
    url = f'mysql://root:{quote(database_secret, safe="")}@127.0.0.1:43318/{schema}'
    storage = ReadOnlyStorage('127.0.0.1',49012,False,storage_user,storage_secret,schema.replace('_','-'))
    documents = ReadOnlyDocuments(url,url,storage)
    return url, documents, FullIllustrationPublication(documents)


async def _options(product_id):
    _, _, publication = connection(product_id)
    _, release_id, registration_id = TARGETS[product_id]
    projected = await publication.read(product_id, release_id=release_id, registration_id=registration_id, project=False)
    if projected is None:
        raise TrialUnavailable('该产品的已验隔离登记当前不可读。')
    registration = projected['registration']
    axes = {key: {field: spec[field] for field in ('kind', 'required', 'allowed_values') if field in spec}
            for key, spec in registration.get('scenario_axis_contracts', {}).items()}
    if not axes:
        from baoxian_api.scenario_axes import _contracts
        axes = _contracts(dict(fixed_cash_profiles=registration.get('cash_scenarios',[])))
    dividends = []
    for kind, field in [('brochure_fixed_cash', 'cash_scenarios'), ('brochure_direct_addition', 'addition_scenarios')]:
        for item in registration.get(field, []):
            ref=item.get('reference_case',{})
            terms=ref.get('conditions') or next((t['conditions'] for t in registration['tables']
                if (t['table_key'],t['case_id'])==(ref.get('table_key'),ref.get('case_id'))),{})
            dividends.append(dict(kind=kind, id=item['scenario_id'], pay=terms.get('payment_years'), method=item.get('method', 'addition' if field == 'addition_scenarios' else 'paid_up')))
    if product_id == 214:
        cash = next((t['conditions'] for t in registration['tables'] if t['case_id']=='case-2'
                     and t['conditions'].get('dividend_method')=='accumulate'), None)
        if cash and not any(v['method']=='accumulate' for v in dividends):
            dividends.append(dict(kind=None, id='214-case2-cash', method='accumulate',
                                  pay=cash['payment_years'], curveOnly=True))
    default = next((v['id'] for v in dividends if product_id==415 and v['method']=='accumulate'), None)
    return dict(axes=axes, dividends=dividends, defaultDividend=default, curve=product_id in SUPPORTED, contract=registration.get('contract_term'),
                relationship=RIDER_RELATIONSHIPS.get(product_id),
                release=release_id, registration=registration_id)


@lru_cache(maxsize=31)
def options(product_id):
    from payment_options import for_product
    from dividend_methods import describe
    base = published_data(product_id)['options'] if published_data is not None else asyncio.run(_options(product_id))
    return dict(base, paymentChoices=for_product(product_id), dividendPolicy=describe(product_id))


async def _snapshot(product_id):
    from baoxian_api.illustration import prepare_reader

    url, documents, publication = connection(product_id)
    _, expected_release, expected_registration = TARGETS[product_id]
    active = await publication.publication.resolve_release(product_id)
    if active is None or active[0]['id'] != expected_release:
        raise TrialUnavailable('隔离发布版次与验收登记不一致。')
    snapshot = await publication.wrap_reader(prepare_reader(documents,url))(product_id)
    receipt = (snapshot.get('full_illustration_registration') or {}).get('receipt') or {}
    if receipt.get('release_id') != expected_release or receipt.get('id') != expected_registration:
        raise TrialUnavailable('本次读取的发布或登记与已验版本不一致。')
    return snapshot


@lru_cache(maxsize=0 if SEALED else 4)
def snapshot(product_id):
    if published_data is not None:
        return published_data(product_id)['snapshot']
    frozen = asyncio.run(_snapshot(product_id))
    if product_id == 17:
        from product17 import apply_preview
        return apply_preview(frozen)
    if product_id == 20:
        from product20 import apply_preview
        return apply_preview(frozen)
    return frozen


KEYS = {'age', 'sex', 'payment_years', 'payment_mode', 'annual_premium', 'single_premium',
        'basic_amount', 'coverage_years', 'care_max_years', 'scenario_axes', 'dividend_scenario_id', 'table_key'}
LABELS = {'age':'投保年龄', 'sex':'性别', 'payment_years':'缴费年数', 'payment_mode':'交费方式',
          'annual_premium':'年交保费', 'single_premium':'趸交保费', 'basic_amount':'基本保额',
          'coverage_years':'保障年数', 'care_max_years':'最长护理期', 'table_key':'适用现价表',
          'premium_rate':'匹配的费率', 'cash_value':'匹配的现金价值'}


def illustration_snapshot(pid):
    """Supply the explicit lifetime clause for early registrations in the review projection."""
    frozen=snapshot(pid)
    terms={23:(265,1,"本产品的保险期间为被保险人终身"),
           317:(1614,2,"保险合同的保险期间为被保险人终身"),
           363:(954,1,"本产品的保险期间为被保险人终身")}
    if frozen.get('contract_term') or pid not in terms:
        return frozen
    doc,page,quote=terms[pid]
    original=frozen['full_illustration_registration']
    reg=original['registration']
    if reg['sources']['brochure']['document_id']!=doc:
        return frozen
    ref='review-life'
    evidence={**reg['evidence'],ref:dict(source_ref='brochure',page=page,quote=quote)}
    contract=dict(kind='whole_life',evidence_refs=[ref])
    registration=dict(reg,contract_term=contract,evidence=evidence)
    return dict(frozen,contract_term=contract,
                full_illustration_registration=dict(original,registration=registration))


def single_view(frozen):
    """#17 PDF 239 and #317 PDF 1612/1613: the one-off columns share the per-1000 premium header."""
    def segment_view(segment):
        measure=segment['measure']
        if measure.get('denominator')!='annual_premium' or segment['conditions'].get('payment_mode')=='annual':
            return segment
        conditions=dict(segment['conditions'],payment_mode='single')
        return dict(segment,conditions=conditions,measure=dict(measure,denominator='single_premium'))
    def view(artifact):
        src=artifact['result']
        return dict(artifact,result=dict(src,segments=[segment_view(s) for s in src['segments']]))
    projection={**frozen, **{k:[view(a) for a in frozen[k]] for k in ('rates','cash_values')}}
    if frozen['product_id']==17:
        # Guaranteed dividend is zero for a single premium too. Keep all other conditions.
        from copy import deepcopy
        original=frozen['full_illustration_registration']
        reg=original['registration']
        tables=deepcopy(reg['tables'])
        for table in tables:
            for col in table['columns']:
                binding=col['binding']
                if binding.get('result_key')=='normal.guaranteed_dividend_zero':
                    for condition in binding['facts']['eligible'][1:]:
                        if condition==['eq',['fact','payment_mode','string'],'annual']:
                            condition[2]='single'
        projection['full_illustration_registration']=dict(original,registration=dict(reg,tables=tables))
    return projection


def _calculate(product_id, supplied, *, include_raw=False):
    from baoxian_api.illustration_tools import FullConditions, full_illustration
    from baoxian_api.insurance_service import InsuranceService

    if not isinstance(supplied, dict) or set(supplied) - KEYS:
        raise ValueError('试算条件包含不支持的字段。')
    from payment_options import validate
    validate(product_id, supplied)
    fields = dict(supplied)
    dividend_id = fields.pop('dividend_scenario_id',None)
    if dividend_id:
        matches = [item for item in options(product_id)['dividends'] if item['id'] == dividend_id]
        if len(matches) != 1:
            raise ValueError('请选择本产品已登记的红利场景。')
        fields['dividend_method'] = matches[0]['method']
        if not matches[0].get('curveOnly'):
            fields.update(dividend_scenario=matches[0]['kind'], dividend_scenario_id=dividend_id)
    for field in ('annual_premium','single_premium','basic_amount'):
        value = fields.get(field)
        if value is not None:
            normalized = canonical_yuan(value)
            if normalized is None:
                raise ValueError(f'{LABELS[field]}请输入有效的正数金额。')
            fields[field] = normalized
    if len([field for field in ('annual_premium','single_premium','basic_amount') if fields.get(field) is not None]) != 1:
        raise ValueError('请填写一种试算金额。')
    data = FullConditions.model_validate(fields)
    frozen = illustration_snapshot(product_id)
    if product_id in (17,317) and data.is_single:
        frozen=single_view(frozen)
    term = resolve_term(frozen,data.model_dump())
    if term['kind'] in ('fixed','to_age','whole_life'):
        expected = term.get('years')
        if data.coverage_years is not None and data.coverage_years != expected:
            raise ValueError(f'该组合的保障期间已确定为{str(expected)+"年" if expected is not None else "终身"}，请使用确定值。')
        fields['coverage_years'] = expected if term.get('native_input') else None
        data = FullConditions.model_validate(fields)
    raw, result = InsuranceService(None).calculate(product_id,full_illustration,data,snapshot=frozen)
    if include_raw:
        return data, frozen, result, term, raw
    return data, frozen, result, term


def finish_trial(pid,case,data,frozen,raw,result,factor):
    # Keep each publication table available. Open the table matching the actual request first.
    specs = frozen.get('full_illustration_registration',{}).get('registration',{}).get('tables',[])
    lookup = {(t['table_key'],t['case_id']):t['conditions'] for t in specs}
    inputs = {**data.model_dump(), **(data.scenario_axes or {})}
    def order(t):
        conditions = lookup.get((t['table_key'],t.get('case_id')), {})
        mismatches = sum(inputs[k] != v for k,v in conditions.items() if inputs.get(k) is not None
                         and k not in ('basic_amount','annual_premium','single_premium','coverage_years'))
        if pid == 268 and conditions and inputs.get('education_end_age') is not None:
            mismatches += 10*(conditions['age']+conditions['coverage_years'] != inputs['education_end_age'])
        unavailable = sum(c.get('status')=='not_applicable' for row in t['rows'] for c in row['cells'])
        return (not t.get('conditions_match'),mismatches,(t['missing']+unavailable)/max(1,len(t['rows'])*len(t['columns'])))
    case['tables'].sort(key=order)
    if case['tables'] and pid in {23,115,164,217,265,363,415}:
        from normal_display import complete_normal
        complete_normal(pid,case,data,frozen,raw,result,factor)
        if SEALED:
            import normal_display
            from settlement_review import mark_uncertain
            mark_uncertain(case,frozen,result,normal_display)
    for table in case['tables']:
        table['missing']=sum(bool(c.get('gap')) for row in table['rows'] for c in row['cells'])
    if case['tables']:
        case['publication_status']='partial' if case['tables'][0]['missing'] else ('estimated' if case.get('curve',{}).get('estimatedCells') else 'complete')


    if raw.get('rate_source') and raw['rate_source'].get('brochure_case_basis'):
        from brochure_basis import annotate
        annotate(case,raw)


def run_trial(product_id, supplied):
    start = perf_counter()
    stages = {}
    def mark(name):
        stages[name] = round((perf_counter()-start)*1000, 2)
    try:
        response = _run_trial(product_id, supplied, mark)
        mark('display')
        response['trace'] = dict(product=product_id,release=TARGETS[product_id][1],
                                 registration=TARGETS[product_id][2],elapsedMs=stages,
                                 reference=(response['case'].get('curve') or {}).get('referenceId'))
        return response
    finally:
        logging.getLogger('illustration').info('product=%s elapsed_ms=%s', product_id, stages)


def _reference(pid, fields, method, factor):
    opts=options(pid)
    policy=opts.get("dividendPolicy") or {}
    if method not in {v["id"] for v in policy.get("methods",[])}:
        raise ValueError("本产品不支持所选红利实现方式。")
    refs=opts["dividends"]
    key=fields.get("dividend_scenario_id")
    if key and not any(v['id']==key for v in refs):
        raise ValueError("请选择本产品已登记的红利场景。")
    desired="accumulate" if method=="offset" else method
    if pid==363:
        desired="cash"
    def manner(v):
        if v['method']=='addition' and policy['distribution']=='现金红利':
            return 'paid_up'
        return v['method']
    candidates=[v for v in refs if manner(v)==desired]
    if not candidates:
        candidates=[v for v in refs if manner(v) in ('cash','accumulate')] or refs
    if candidates:
        ref=next((v for v in candidates if v['id']==key),None)
        if not ref:
            ref=next((v for v in candidates if v.get('pay')==fields.get('payment_years')),candidates[0])
        fields['dividend_scenario_id']=ref['id']


def _run_trial(product_id, supplied, mark):
    if not isinstance(supplied,dict):
        raise ValueError('试算条件格式无效。')
    supplied = dict(supplied)
    partner_basic = supplied.pop('partner_basic_amount', None)
    factor=supplied.pop('dividend_factor',100 if product_id in SUPPORTED else None)
    if product_id in SUPPORTED and factor is None:
        factor=100
    method=supplied.pop('dividend_option',None)
    rate=supplied.pop('accumulation_rate',None)
    if method:
        _reference(product_id,supplied,method,factor)
    elif rate is not None:
        raise ValueError("请先选择红利实现方式。")
    data, frozen, result, term, raw = _calculate(product_id,supplied,include_raw=True)
    mark('engine')
    def finish(case, scale):
        finish_trial(product_id,case,data,frozen,raw,result,scale)
        if method:
            from dividend_methods import apply
            apply(product_id,case,data,frozen,raw,result,scale,method,rate)
            case['dividend_option']=method
            if rate is not None:
                case['accumulation_rate']=rate
            mark('dividend_method')
    if (factor is not None and result.get('basic_amount') and not result.get('issue')
            and not set(result.get('missing',[])).difference({'annual_premium'} if data.is_single else set())
            and result.get('rows') and result.get('publication_tables',{}).get('tables')):
        case=estimate(product_id,frozen,data,raw,result,factor)
        mark('dividend')
        finish(case,factor)
        return dict(case=case,status=case['publication_status'],term=term,registration=TARGETS[product_id][2],
                    missing=[LABELS.get(k,k) for k in result.get('missing',[])],warnings=[],documents=[])
    case = format_case(result, projected=frozen.get('full_illustration_registration'))
    if preview := frozen.get('review_preview'):
        case['review_preview'] = preview
        if product_id == 17:
            from product17 import add_calculation_trace
            add_calculation_trace(case,result)
    if not (result.get('rows') and any(table['rows'] for table in case['tables'])):
        case['tables'] = []
    finish(case,None)
    extra_documents = []
    if partner_basic is not None:
        if product_id not in PAIR:
            raise ValueError('当前没有此附险的同版主险试算发布。')
        if data.is_single or data.age is None or data.payment_years is None or data.sex is None:
            raise ValueError('主附险联合演示需要相同的投保年龄、性别和期交年数。')
        duration = term.get('years') or data.coverage_years
        if not duration:
            raise ValueError('请选择可同时用于主险和附险的保障期间。')
        end_age = data.age + duration
        if end_age != 75:
            raise ValueError('已绑定的主附险组合仅支持保障至75岁。')
        other_id = 115 if product_id == 114 else 114
        partner = dict(age=data.age,sex=data.sex,payment_years=data.payment_years,payment_mode='annual',basic_amount=partner_basic)
        if other_id == 115:
            partner['scenario_axes'] = {'coverage_to_age':end_age}
        else:
            partner['coverage_years'] = duration
        _, other_frozen, other, _ = _calculate(other_id,partner)
        m, r, rider_snapshot = (result,other,other_frozen) if product_id == 114 else (other,result,frozen)
        other_case = format_case(other,projected=other_frozen.get('full_illustration_registration'))
        combined = combine(m,r,rider_snapshot,dict(age=data.age,payment_years=data.payment_years,terminal=end_age))
        main_case, rider_case = (case,other_case) if product_id == 114 else (other_case,case)
        paired_cash_display(combined,main_case,rider_case)
        # Keep original table provenance scoped to the partner and preserve each contract separately.
        for source in other_case['sources']:
            case['sources']['partner_'+source] = other_case['sources'][source]
        for key, evidence in other_case['evidence'].items():
            case['evidence']['partner_'+key] = {**evidence,'source_ref':'partner_'+evidence['source_ref']}
        for table in other_case['tables']:
            table['title'] = ('附险 · ' if other_id == 115 else '主险 · ') + table['title']
            table['source_ref'] = 'partner_'+table['source_ref']
            for note in table.get('footnote_text',[]):
                note['source_ref'] = 'partner_'+note['source_ref']
            for col in table['columns']:
                col['evidence_refs'] = ['partner_'+ref for ref in col.get('evidence_refs',[])]
            for row in table['rows']:
                for cell in row['cells']:
                    cell['source_ref'] = 'partner_'+cell.get('source_ref','brochure')
                    cell['evidence_refs'] = ['partner_'+ref for ref in cell.get('evidence_refs',[])]
                    if original := cell.get('original'):
                        cell['original'] = {**original,'source_ref':'partner_'+original.get('source_ref','brochure')}
                    if approx := cell.get('approximation'):
                        approx['source_ref'] = 'partner_'+(approx.get('source_ref') or 'brochure')
        case['sources'].update(main_brochure={'document_id':574},rider_brochure={'document_id':578},rider_clause={'document_id':577})
        case['evidence']['pair-ci'] = dict(source_ref='rider_clause',page=5,quote='重大疾病演示按附险基本保额与主险和附险身故金额之和取大。')
        by_year = {row['year']:row['cells'][-1] for row in combined['rows']}
        for table in rider_case['tables']:
            for row in table['rows']:
                joint = by_year.get(row['year'])
                if not joint or joint['gap']:
                    continue
                for col, cell in zip(table['columns'],row['cells']):
                    if col['column_key']=='critical_illness':
                        cell.clear()
                        cell.update(joint)
            table['missing'] = sum(bool(c.get('gap')) for r in table['rows'] for c in r['cells'])
        mark('main_rider')
        case['tables'] = [table for table in (combined,*case['tables'],*other_case['tables']) if table['rows']]
        extra_documents = paired_documents(other_id)
        case['publication_status'] = 'partial' if combined['missing'] or not combined['rows'] else 'complete'
    return dict(case=case, status=result.get('status'), missing=[LABELS.get(k,k) for k in result.get('missing',[])],
                issue=result.get('axis_issue') or result.get('issue'),
                table_keys=result.get('table_keys'), warnings=result.get('non_guaranteed_gaps', []), term=term,
                registration=TARGETS[product_id][2], documents=extra_documents)


def trial_term(product_id, supplied):
    from baoxian_api.illustration_tools import FullConditions

    if not isinstance(supplied, dict) or set(supplied) - KEYS:
        raise ValueError('保障期间查询包含不支持的字段。')
    return resolve_term(illustration_snapshot(product_id),FullConditions.model_validate(supplied).model_dump())
