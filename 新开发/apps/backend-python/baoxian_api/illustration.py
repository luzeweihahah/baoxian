"""Read-only annual illustrations. Monetary values retain source precision."""
import asyncio
from decimal import Decimal
import re
from typing import Literal

from .illustration_rules import binding, apply_reviewed
from pydantic import BaseModel, ConfigDict, Field


class RateConditions(BaseModel):
    model_config = ConfigDict(extra='forbid')
    sex: Literal["male", "female"] | None = None
    payment_years: int | None = Field(default=None, strict=True, gt=0, le=130)
    age: int | None = Field(default=None, strict=True, ge=0, le=130)
    annual_premium: Decimal | None = Field(default=None, gt=0, lt=Decimal('1e14'), max_digits=64)
    basic_amount: Decimal | None = Field(default=None, gt=0, lt=Decimal('1e14'), max_digits=64)


class Conditions(RateConditions):
    scenario: Literal['survival', 'surrender', 'death'] = 'survival'
    exit_year: int | None = Field(default=None, strict=True, ge=0, le=130)
    table_key: str | None = Field(default=None, max_length=300)


def read_external(definition, **coordinates):
    from .external_cash_value import lookup
    return lookup(definition, **coordinates)


def prepare_reader(documents, database_url, *, include_formulas=True):
    from .formula_inputs import FormulaInputService
    from .formula_workflow import read_product_formulas
    from .product_formulas import MySQLProductFormulaRepository
    inputs = FormulaInputService(documents)
    repository = MySQLProductFormulaRepository(database_url)

    async def read_formulas(product_id, numeric=None):
        if include_formulas:
            return await read_product_formulas(inputs, repository, product_id, numeric_repository=numeric)
        return []

    async def read(product_id):
        try:
            from .numeric_artifacts import NumericTableArtifactRepository
        except ModuleNotFoundError as exc:
            if exc.name != __package__ + '.numeric_artifacts':
                raise
            return dict(formulas=await read_formulas(product_id), rates=[],
                        gaps=['当前后端未安装归一费率产物读取模块'])
        numeric = NumericTableArtifactRepository(documents)
        formulas = await read_formulas(product_id, numeric)
        from pymysql.err import ProgrammingError
        try:
            records = await asyncio.to_thread(documents._query, documents.product, """
                SELECT a.id FROM numeric_table_artifact a JOIN document d
                  ON a.document_id=d.id AND a.product_id=d.product_id AND a.source_sha256=d.sha256
                WHERE a.product_id=%s AND d.type='rate_table' AND d.link_status='current'
                ORDER BY a.id
            """, (product_id,))
        except ProgrammingError as error:
            if error.args[0] != 1146:
                raise
            return dict(formulas=formulas, rates=[], gaps=['当前产品库缺少数值产物登记表'])
        rates, failures = [], []
        from .documents import LayoutStorageError
        for record in records:
            try:
                artifact = await numeric.read(product_id, record['id'])
                if artifact:
                    rates.append(artifact)
            except (ValueError, LayoutStorageError):
                failures.append(f"费率产物 {record['id']} 未通过读回校验")
        return dict(formulas=formulas, rates=rates, gaps=failures)
    return read


def money(value):
    return format(value, 'f') if value is not None else None


def supported(product_id, rule):
    refs = rule.get('evidence_pages', [])
    numeric = rule.get('numeric_artifact_readback', [])
    return (len(numeric) == len(rule['definition'].get('numeric_artifacts', [])) and rule['product_id'] == product_id and rule['review_status'] == 'supported' and bool(refs)
            and all(r['status'] == 'read' for r in refs + numeric))


def rate_for(product_id, rates, coordinates):
    matches = []
    for artifact in rates:
        if artifact['source']['product_id'] != product_id or artifact['result']['document_type'] != 'premium_rate':
            continue
        for obs in artifact['result']['observations']:
            if obs['status'] != 'value' or obs['conditions'] != coordinates:
                continue
            measure = obs['measure']
            if measure['unit'] != 'CNY' or {measure['denominator'], measure['quantity']} != {'annual_premium', 'sum_assured'}:
                continue
            matches.append((artifact, obs))
    return matches[0] if len(matches) == 1 else (None, None)


def resolve_rate(product_id, rates, coords, premium, basic):
    artifact, obs = rate_for(product_id, rates, coords)
    if obs is None:
        return premium, basic, None, 'rate_unavailable'
    value, basis = Decimal(obs['value']), Decimal(str(obs['measure']['basis']))
    if value <= 0 or basis <= 0:
        return premium, basic, None, 'rate_unavailable'

    measure = obs['measure']
    source = dict(**artifact['source'], artifact_id=artifact['artifact_id'], cell=obs['source'],
                  measure=measure, rate=obs['value'], conditions=coords)
    premium_per_basic = measure['quantity'] == 'annual_premium'
    if premium is None and basic is not None:
        premium = basic * value / basis if premium_per_basic else basic * basis / value
    elif premium is not None:
        estimated = premium * basis / value if premium_per_basic else premium * value / basis
        if basic is not None and estimated != basic:
            return None, None, source, 'amount_mismatch'
        basic = estimated
    return premium, basic, source, None


def illustration(product_id, snapshot, conditions, lookup=read_external, *, years=None, include_cash=True):
    if isinstance(snapshot, list):
        snapshot = dict(formulas=snapshot, rates=[])
    rules, rates = snapshot['formulas'], snapshot['rates']
    if include_cash and conditions.table_key is None and conditions.sex and conditions.payment_years:
        sex = {'male': '男', 'female': '女'}[conditions.sex]
        keys = {key for rule in rules if supported(product_id, rule)
                and rule['definition'].get('kind') == 'external_cash_value_fit'
                for key, table in rule['definition']['tables'].items()
                if table.get('sex') == sex and table.get('payment_years') == conditions.payment_years
                and table.get('table_type') == '现金价值'}
        if len(keys) == 1:
            conditions = conditions.model_copy(update={'table_key': keys.pop()})
    effective = conditions
    gaps = list(snapshot.get('gaps', []))
    coords = dict(age=conditions.age, sex=conditions.sex, payment_years=conditions.payment_years)
    # Structured table axes can supply conditions already selected in the UI.
    for rule in rules if conditions.table_key else ():
        if not supported(product_id, rule) or rule['definition'].get('kind') != 'external_cash_value_fit':
            continue
        table = rule['definition'].get('tables', {}).get(conditions.table_key)
        if table:
            axes = dict(sex={'男':'male', '女':'female'}.get(table.get('sex')), payment_years=table.get('payment_years'))
            for key, value in axes.items():
                if value is None:
                    continue
                if coords[key] not in (None, value):
                    return dict(product_id=product_id, conditions=conditions.model_dump(mode='json'), status='needs_conditions',
                                rows=[], missing=[key], table_keys=[conditions.table_key], gaps=['所选表条件与输入冲突'])
                coords[key] = value
    premium, basic, rate_source, rate_issue = resolve_rate(
        product_id, rates, coords, conditions.annual_premium, conditions.basic_amount)
    if rate_issue == 'rate_unavailable':
        gaps.append('无唯一匹配的已发布费率格')
    elif rate_issue == 'amount_mismatch':
        gaps.append('给定保费与保额不符合已发布费率')
    effective = conditions.model_copy(update=dict(annual_premium=premium, basic_amount=basic))
    exit_year = conditions.exit_year if conditions.scenario != 'survival' else None
    needed = None if years is None else set(years)
    if needed is not None and exit_year is not None:
        needed.add(exit_year)
    result = (_cash(product_id, rules, effective, lookup, needed) if include_cash else
              dict(product_id=product_id, table_keys=[], missing=[], rows=[], gaps=[], status='partial'))
    if rate_source:
        result['rate_source'] = rate_source
    result.update(basic_amount=money(basic), annual_premium=money(premium), conditions=conditions.model_dump(mode='json'))
    result['gaps'].extend(gaps)
    if rates:
        result['missing'].extend(k for k,v in coords.items() if v is None and k not in result['missing'])
        if conditions.annual_premium is None and conditions.basic_amount is None and not ({'basic_amount', 'annual_premium'} & set(result['missing'])):
            result['missing'].append('annual_premium')
    if result['missing']:
        result['status'] = 'needs_conditions'
    reviewed = [(rule, *match) for rule in rules if supported(product_id, rule) and (match := binding(rule))]
    if reviewed:
        result['assumptions'] = ['被保险人生存且合同持续有效', '按期足额交费，基本保额未变，无欠款、贷款及扣减']
        if needed is None or needed:
            apply_reviewed(result, reviewed, coords['age'], coords['payment_years'], premium, basic,
                           through_year=max(needed) if needed is not None else None)
    duration = coords['payment_years']
    if duration and premium is not None and coords['age'] is not None:
        if not result['rows']:
            result['rows'] = [dict(source_year=None, policy_year=y, attained_age=coords['age']+y,
                                   cash_value=None, benefit=None) for y in range(1, duration+1)
                              if needed is None or y in needed]
        for row in result['rows']:
            year = row.get('policy_year', row['source_year'])
            if year > 0:
                row.update(policy_year=year, premium=money(premium if year <= duration else Decimal(0)),
                           cumulative_premium=money(premium * min(year, duration)))
    if conditions.scenario != 'survival':
        if conditions.exit_year is None:
            result['missing'].append('exit_year')
            result['status'] = 'needs_conditions'
        else:
            year = conditions.exit_year
            result['rows'] = [r for r in result['rows'] if r.get('policy_year', r['source_year']) <= year]
            exit_row = next((r for r in result['rows'] if r.get('policy_year', r['source_year']) == year), {})
            surrender = conditions.scenario == 'surrender'
            result['exit'] = dict(scenario=conditions.scenario, year=year, time='年末，已发生给付后',
                                  amount=exit_row.get('cash_value' if surrender else 'death_benefit'),
                                  quality=exit_row.get('quality') if surrender else None)
    if needed is not None:
        result['rows'] = [row for row in result['rows'] if row.get('policy_year', row['source_year']) in needed]
    return result


def _cash(product_id, rules, conditions, lookup, years):
    tables = {}
    gaps = []
    for rule in rules:
        if rule['product_id'] != product_id:
            continue
        definition = rule['definition']
        if not supported(product_id, rule):
            gaps.append(f"公式 {rule['id']} 的审核或引用未通过")
            continue
        if definition.get('kind') == 'external_cash_value_fit' and definition.get('version') == 1:
            for key, table in definition['tables'].items():
                if table.get('table_type') == '现金价值':
                    tables.setdefault(key, []).append((rule, table))
        elif binding(rule) is None:
            gaps.append(f"公式 {rule['id']} 缺少可执行适配")
    result = dict(product_id=product_id, table_keys=sorted(tables), missing=[], rows=[], gaps=gaps,
                  status='partial', conditions=conditions.model_dump(mode='json'))
    if not tables:
        gaps.append('没有通过引用核验的现价表')
        return result
    key = conditions.table_key
    if key not in tables:
        result['missing'].append('table_key')
    if conditions.age is None:
        result['missing'].append('age')
    if result['missing']:
        result['status'] = 'needs_conditions'
        return result
    if len(tables[key]) != 1:
        gaps.append('所选条件匹配多个公式版本')
        return result
    rule, table = tables[key][0]
    result['source'] = dict(formula_id=rule['id'], document_id=rule['document_id'],
                            page=table['page'], table_id=table['table_id'],
                            unit=table['unit'], parameter_sha256=rule['definition'].get('parameter_sha256'),
                            source_sha256=rule['definition'].get('source_sha256'))
    ranges = table['domain'].get(str(conditions.age), [])
    result['ages'] = sorted(int(age) for age in table['domain'])
    if not ranges:
        gaps.append('投保年龄超出现价模型已验证范围')
        return result
    unit = re.fullmatch(r'(?:以)?每\s*([1-9]\d*)\s*元\s*(年交保险费|年缴保险费|基本保险金额|基本保额)(?:为单位)?', table['unit'].strip())
    scale = None
    if unit:
        field = 'annual_premium' if '保险费' in unit[2] else 'basic_amount'
        amount = getattr(conditions, field)
        result['source']['cash_value_basis'] = dict(input=field, amount=money(amount),
                                                   table_unit_amount=unit[1])
        if amount is None:
            result['missing'].append(field)
            result['status'] = 'needs_conditions'
        else:
            scale = amount / Decimal(unit[1])
    else:
        gaps.append('现价表计量基数未识别')
    result['cash_value_domain'] = ranges
    first, last = ranges[0][0], ranges[-1][1]
    selected_years = range(first, last + 1) if years is None else sorted(y for y in years if first <= y <= last)
    for year in selected_years:
        row = dict(source_year=year, attained_age=conditions.age + year, cash_value=None,
                   benefit=None, death_benefit=None, cumulative_benefit=None, quality=None)
        result['rows'].append(row)
        try:
            prediction = lookup(rule['definition'], table_key=key, age=conditions.age, year=year)
        except ValueError:
            row['gap'] = '该年无已验证的现价'
            continue
        row.update(quality=prediction['quality'], source_value=str(prediction['value']),
                   source_absolute_tolerance=str(prediction['absolute_tolerance']),
                   relative_tolerance=str(prediction['relative_tolerance']))
        if scale is not None:
            row.update(cash_value=money(Decimal(str(prediction['value'])) * scale),
                       absolute_tolerance=money(Decimal(str(prediction['absolute_tolerance'])) * scale))
    return result
