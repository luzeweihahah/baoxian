"""Read-only annual illustrations. Monetary values retain source precision."""
import asyncio
from decimal import Decimal
import re
from typing import Literal

from .agent_runtime.numeric_table_model import iter_observations
from .cash_value_model import KIND
from .external_cash_value import is_cash_model
from .illustration_rules import binding, apply_reviewed
from pydantic import BaseModel, ConfigDict, Field, model_validator, PrivateAttr, StrictStr, StrictInt, StrictBool


class RateConditions(BaseModel):
    model_config = ConfigDict(extra='forbid')
    sex: Literal["male", "female"] | None = None
    payment_years: int | None = Field(default=None, strict=True, gt=0, le=130)
    age: int | None = Field(default=None, strict=True, ge=0, le=130)
    annual_premium: Decimal | None = Field(default=None, gt=0, lt=Decimal('1e14'), max_digits=64)
    basic_amount: Decimal | None = Field(default=None, gt=0, lt=Decimal('1e14'), max_digits=64)
    payment_mode: Literal['annual', 'single'] | None = None
    coverage_years: int | None = Field(default=None, strict=True, gt=0, le=130)
    single_premium: Decimal | None = Field(default=None, gt=0, lt=Decimal('1e14'), max_digits=64)
    care_max_years: int | None = Field(default=None, strict=True, gt=0, le=130, description='附险最长护理给付期（年），仅用于有相应费率条件的产品')

    scenario_axes: dict[str, StrictStr | StrictInt | StrictBool | None] = Field(default_factory=dict, max_length=30)
    _scenario_numeric: dict = PrivateAttr(default_factory=dict)
    _scenario_facts: dict = PrivateAttr(default_factory=dict)
    _scenario_without_coverage_years: dict = PrivateAttr(default_factory=dict)
    _scenario_target_years: int | None = PrivateAttr(default=None)
    _scenario_whole_life: bool = PrivateAttr(default=False)
    _scenario_admitted: bool = PrivateAttr(default=False)

    @model_validator(mode='after')
    def check_scenario_axes(self):
        reserved=set(type(self).model_fields)|{'normal_contract','normal_waiting','no_changes','no_deductions',
            'policy_year','policy_year_start_age','policy_year_end_age','attained_age','issue_age','premium','cumulative_premium','cash_value','fixed_cash','rate_role','valuation_role','timing','cash_component','year','source_year','year_scope','contract_term','contract_years',
            'dividend_method','dividend_scenario','dividend_scenario_id','scenario','exit_year','exit_timing','table_key','bonus_amount','paid_up_addition_amount'}
        if set(self.scenario_axes)&(reserved|{'direct_addition'}) or any(k.startswith(('fixed_','direct_')) for k in self.scenario_axes):
            raise ValueError('scenario_axes_cannot_override_standard_conditions')
        return self

    @model_validator(mode='after')
    def check_payment(self):
        if self.is_single and (self.payment_mode == 'annual' or self.payment_years not in (None, 1)
                               or self.annual_premium is not None):
            raise ValueError('趸交使用 single_premium，交费次数为 1')
        return self

    @property
    def is_single(self):
        return self.payment_mode == 'single' or self.single_premium is not None

    def rate_coordinates(self, numeric_use='rates'):
        coords = dict(age=self.age, sex=self.sex, payment_years=1 if self.is_single else self.payment_years)
        if self.is_single:
            coords['payment_mode']='single'
            if self.coverage_years is not None or not self._scenario_without_coverage_years.get(numeric_use):
                coords['coverage_years']=self.coverage_years
        elif self.coverage_years is not None:
            coords['coverage_years'] = self.coverage_years
        if self.care_max_years is not None:
            coords['care_max_years'] = self.care_max_years
        coords.update(self._scenario_numeric.get(numeric_use,{}))
        return coords


class Conditions(RateConditions):
    scenario: Literal['survival', 'surrender', 'death'] = 'survival'
    exit_year: int | None = Field(default=None, strict=True, ge=0, le=130)
    exit_timing: Literal['year_end', 'event_day'] = 'year_end'
    table_key: str | None = Field(default=None, max_length=300)
    bonus_amount: Decimal | None = Field(default=None, ge=0, lt=Decimal('1e14'), max_digits=64)
    paid_up_addition_amount: Decimal | None = Field(default=None, ge=0, lt=Decimal('1e14'), max_digits=64)


ADDITION_TABLE_TYPES = ('增额红利现金价值', '交清增额现金价值')
OPTIONAL_RATE_AXES = frozenset({'coverage_years', 'care_max_years'})
UNVERIFIED_PREMIUM_BASIS = '该表交费方式与保费分母待同版核证。请提供指定时点的实际保单现价或已核实的分母，当前仅提供表单位值。'


def cash_value_basis(definition, table):
    if definition.get('kind') == KIND:
        return table['basis']['denominator'], table['basis']['amount']
    unit = re.fullmatch(
        r'(?:以)?每\s*([1-9]\d*)\s*元\s*(年交保险费|年缴保险费|基本保险金额|基本保额|增额红利)(?:为单位)?',
        table['unit'].strip(),
    )
    if unit is None:
        return None, None
    field = {'增额红利': 'bonus_amount', '年交保险费': 'annual_premium', '年缴保险费': 'annual_premium'}.get(
        unit[2], 'basic_amount')
    return field, unit[1]


def _legacy_single_table(definition, key, table):
    # Legacy exports have no payment_mode. Their table key retains the original
    # payment label, which distinguishes lump sum from one year of annual pay.
    return (definition.get('kind') != KIND and table.get('payment_years') == 1
            and any(label in ('趸交', '一次性交付', '一次性支付') for label in key.split('|')))


def read_external(definition, **coordinates):
    from .external_cash_value import lookup
    return lookup(definition, **coordinates)


def prepare_reader(documents, database_url, *, include_formulas=True):
    from .formula_inputs import FormulaInputService
    from .formula_workflow import read_product_formulas
    from .product_formulas import MySQLProductFormulaRepository
    inputs = FormulaInputService(documents)
    repository = MySQLProductFormulaRepository(database_url)

    async def read_formulas(product_id, numeric=None, cache=None):
        if include_formulas:
            return await read_product_formulas(inputs, repository, product_id, numeric_repository=numeric,
                                               numeric_cache=cache)
        return []

    try:
        from .numeric_artifacts import NumericTableArtifactRepository
    except ModuleNotFoundError as exc:
        if exc.name != __package__ + '.numeric_artifacts':
            raise
        numeric = None
    else:
        numeric = NumericTableArtifactRepository(documents, current_only=True)

    async def read(product_id):
        if numeric is None:
            return dict(formulas=await read_formulas(product_id), rates=[],
                        gaps=['当前后端未安装归一费率产物读取模块'])
        numeric_cache = {}
        from .external_formula_publication import ExternalFormulaPublication
        released = await ExternalFormulaPublication(documents).snapshot(product_id, numeric_cache=numeric_cache) if include_formulas else None
        formulas = released['formulas'] if released is not None else await read_formulas(product_id, numeric, numeric_cache)
        from pymysql.err import ProgrammingError
        try:
            records = await asyncio.to_thread(documents._query, documents.product, """
                SELECT a.id FROM numeric_table_artifact a JOIN document d
                  ON a.document_id=d.id AND a.product_id=d.product_id AND a.source_sha256=d.sha256
                WHERE a.product_id=%s AND d.type IN ('rate_table', 'cash_value_table') AND d.link_status='current'
                ORDER BY a.id
            """, (product_id,))
        except ProgrammingError as error:
            if error.args[0] != 1146:
                raise
            if released is not None:
                return {**released, 'rates': [], 'cash_values': [],
                        'gaps': released['gaps'] + ['当前产品库缺少数值产物登记表']}
            return dict(formulas=formulas, rates=[], gaps=['当前产品库缺少数值产物登记表'])
        rates, cash_values, failures = [], [], []
        from .documents import LayoutStorageError
        for record in records:
            try:
                if record['id'] not in numeric_cache:
                    numeric_cache[record['id']] = await numeric.read(product_id, record['id'])
                artifact = numeric_cache[record['id']]
                if artifact:
                    (rates if artifact['result']['document_type'] == 'premium_rate' else cash_values).append(artifact)
            except (ValueError, LayoutStorageError):
                failures.append(f"数值产物 {record['id']} 未通过读回校验")
        if released is not None:
            return {**released, 'rates': rates, 'cash_values': cash_values, 'gaps': failures + released['gaps']}
        return dict(formulas=formulas, rates=rates, cash_values=cash_values, gaps=failures)
    return read


def money(value):
    return format(value, 'f') if value is not None else None


def supported(product_id, rule):
    refs = rule.get('evidence_pages', [])
    numeric = rule.get('numeric_artifact_readback', [])
    definition = rule['definition']
    if definition.get('kind') == KIND and not any(
            citation['document_id'] == rule['document_id']
            and citation['source_sha256'] == definition.get('source_sha256')
            and citation['layout_sha256'] == definition.get('layout_sha256')
            for citation in rule.get('evidence', ())):
        return False
    return (len(numeric) == len(rule['definition'].get('numeric_artifacts', [])) and rule['product_id'] == product_id and rule['review_status'] == 'supported' and bool(refs)
            and all(r['status'] == 'read' for r in refs + numeric))


def _rate_observations(product_id, rates, coordinates):
    premium_quantity = 'single_premium' if coordinates.get('payment_mode') == 'single' else 'annual_premium'
    for artifact in rates:
        if artifact['source']['product_id'] != product_id or artifact['result']['document_type'] != 'premium_rate':
            continue
        known = {key: value for key, value in coordinates.items() if value is not None}
        for obs in iter_observations(artifact['result'], conditions=known):
            measure = obs['measure']
            if measure['unit'] != 'CNY' or {measure['denominator'], measure['quantity']} != {premium_quantity, 'sum_assured'}:
                continue
            yield artifact, obs


def _find_rate(product_id, rates, coordinates):
    # The quote interface counts one actual payment. Native table axes retain
    # the canonical zero code for lump sum; it is distinct from annual pay 1.
    if coordinates.get('payment_mode') == 'single':
        coordinates = {**coordinates, 'payment_years': 0}
    missing = [key for key, value in coordinates.items() if value is None]
    known = {key: value for key, value in coordinates.items() if value is not None}
    askable_axes = OPTIONAL_RATE_AXES.union(missing)
    exact = []
    required = None
    for artifact, obs in _rate_observations(product_id, rates, coordinates):
        axes = dict(obs['conditions'])
        if axes.get('payment_mode') == 'annual' and 'payment_mode' not in coordinates:
            axes.pop('payment_mode')
        if obs.get('unknown_conditions'):
            continue
        if axes == coordinates:
            exact.append((artifact, obs))
        elif obs['status'] == 'value' and known.items() <= axes.items():
            extra = axes.keys() - known.keys()
            if (extra <= askable_axes and all(axes[key] is not None for key in extra)
                    and Decimal(obs['value']) > 0 and Decimal(str(obs['measure']['basis'])) > 0):
                # Only ask for axes shared by every compatible, usable rate.
                required = extra if required is None else required & extra
    if exact:
        from .numeric_illustration import original_identity
        exact = list({original_identity(artifact, obs): (artifact, obs) for artifact, obs in exact}.values())
        matches = [(artifact, obs) for artifact, obs in exact if obs['status'] == 'value']
        if len(matches) == 1 and len(exact) == 1:
            return matches[0], missing, None
        if all(obs['status'] == 'not_applicable' for _, obs in exact):
            return None, missing, 'rate_not_applicable'
    elif required:
        missing.extend(sorted(required.difference(missing)))
    return None, missing, 'rate_unavailable'


def rate_conditions_unmet(coords, source, issue, missing):
    return (issue == 'rate_not_applicable' or not OPTIONAL_RATE_AXES.isdisjoint(missing)
            or ('care_max_years' in coords and source is None))


def resolve_rate(product_id, rates, coords, premium, basic):
    match, missing, issue = _find_rate(product_id, rates, coords)
    if match is None:
        return premium, basic, None, issue, missing
    artifact, obs = match
    value, basis = Decimal(obs['value']), Decimal(str(obs['measure']['basis']))
    if value <= 0 or basis <= 0:
        return premium, basic, None, 'rate_unavailable', missing

    measure = obs['measure']
    source = dict(**artifact['source'], artifact_id=artifact['artifact_id'], cell=obs['source'],
                  measure=measure, rate=obs['value'], conditions=obs['conditions'],
                  calc_source='original_cell', raw=obs['raw'], axis_sources=obs['axis_sources'],
                  evidence=obs['evidence'])
    premium_per_basic = measure['quantity'] in ('annual_premium', 'single_premium')
    if premium is None and basic is not None:
        premium = basic * value / basis if premium_per_basic else basic * basis / value
    elif premium is not None:
        estimated = premium * basis / value if premium_per_basic else premium * value / basis
        if basic is not None and estimated != basic:
            return None, None, source, 'amount_mismatch', missing
        basic = estimated
    return premium, basic, source, None, missing


def illustration(product_id, snapshot, conditions, lookup=read_external, *, years=None, include_cash=True, exact_only=False):
    if isinstance(snapshot, list):
        snapshot = dict(formulas=snapshot, rates=[])
    if not conditions._scenario_admitted:
        from .scenario_axes import admit_axes
        if axis_issue:=admit_axes(snapshot,conditions):
            return dict(product_id=product_id,conditions=conditions.model_dump(mode='json'),status='needs_conditions' if axis_issue['code']=='scenario_axis_missing' else 'partial',rows=[],missing=[axis_issue['axis']] if axis_issue['code']=='scenario_axis_missing' else [],issue=axis_issue['code'],axis_issue=axis_issue,gaps=[axis_issue['code']],table_keys=[])
    rules, rates = snapshot['formulas'], snapshot['rates']
    coords = conditions.rate_coordinates()
    mode = 'single' if conditions.is_single else 'annual'
    premium_field = 'single_premium' if conditions.is_single else 'annual_premium'
    given_premium = getattr(conditions, premium_field)
    if (not exact_only and include_cash and not snapshot.get('cash_values') and conditions.table_key is None
            and conditions.sex and coords['payment_years']):
        sex = {'male': '男', 'female': '女'}[conditions.sex]
        keys = {key for rule in rules if supported(product_id, rule)
                and is_cash_model(rule['definition'])
                for key, table in rule['definition']['tables'].items()
                if table.get('sex') == sex and table.get('payment_years') == coords['payment_years']
                and table.get('table_type') == '现金价值'
                and table.get('payment_mode', 'annual') == mode
                and (not conditions.is_single or all(coords.get(k) == v for k, v in table.get('rate_conditions', {}).items()))
                and table.get('rate_conditions', {}).get('care_max_years') == conditions.care_max_years}
        if len(keys) == 1:
            conditions = conditions.model_copy(update={'table_key': keys.pop()})
    effective = conditions
    gaps = list(snapshot.get('gaps', []))
    rate_applicable = True
    rate_reference = None
    # Structured table axes can supply conditions already selected in the UI.
    for rule in rules if conditions.table_key and not exact_only else ():
        if not supported(product_id, rule) or not is_cash_model(rule['definition']):
            continue
        table = rule['definition'].get('tables', {}).get(conditions.table_key)
        if table:
            table_mode = table.get('payment_mode', 'annual')
            rate_axes = table.get('rate_conditions', {})
            single_quote = rate_axes.get('payment_mode') == 'single'
            legacy_single = _legacy_single_table(rule['definition'], conditions.table_key, table)
            if conditions.is_single and legacy_single:
                table_mode = 'single'
            if conditions.is_single != single_quote and not (conditions.is_single and legacy_single):
                return dict(product_id=product_id, conditions=conditions.model_dump(mode='json'), status='needs_conditions',
                            rows=[], missing=['payment_mode'], table_keys=[conditions.table_key], gaps=['所选表条件与输入冲突'])
            rate_applicable = rate_applicable and table_mode == mode
            if rule['definition'].get('kind') == KIND:
                rate_reference = rule['definition'].get('rate_source')
            axes = dict(sex={'男':'male', '女':'female'}.get(table.get('sex')), payment_years=table.get('payment_years'))
            axes.update(rate_axes)
            if 'care_max_years' in coords and 'care_max_years' not in rate_axes:
                return dict(product_id=product_id, conditions=conditions.model_dump(mode='json'), status='needs_conditions',
                            rows=[], missing=['care_max_years'], table_keys=[conditions.table_key],
                            gaps=['所选表不适用最长护理给付期条件'])
            for key, value in axes.items():
                if value is None:
                    continue
                if coords.get(key) not in (None, value):
                    return dict(product_id=product_id, conditions=conditions.model_dump(mode='json'), status='needs_conditions',
                                rows=[], missing=[key], table_keys=[conditions.table_key], gaps=['所选表条件与输入冲突'])
                coords[key] = value
    missing_rate = []
    if rate_applicable:
        if rate_reference is not None:
            rates = [rate for rate in rates if all(
                (rate['artifact_id'] if key == 'artifact_id' else rate['source'].get(key)) == value
                for key, value in rate_reference.items())]
        premium, basic, rate_source, rate_issue, missing_rate = resolve_rate(
            product_id, rates, coords, given_premium, conditions.basic_amount)
        if exact_only and rates is snapshot['rates'] and (proof := snapshot.get('_brochure_basis')):
            from brochure_basis import resolve
            premium,basic,rate_source,rate_issue,missing_rate = resolve(
                proof,snapshot,conditions,(premium,basic,rate_source,rate_issue,missing_rate))
        if not rates:
            missing_rate = []
    else:
        premium, basic, rate_source, rate_issue = None, conditions.basic_amount, None, 'rate_unavailable'
    if rate_issue == 'rate_unavailable':
        gaps.append('无唯一匹配的已发布费率格')
    elif rate_issue == 'rate_not_applicable':
        gaps.append('已发布费率表标明该条件组合不适用')
    elif rate_issue == 'amount_mismatch':
        gaps.append('给定保费与保额不符合已发布费率')
    effective = conditions.model_copy(update={premium_field: premium, 'basic_amount': basic})
    exit_year = conditions.exit_year if conditions.scenario != 'survival' else None
    from .contract_year_domain import verified_domain
    domain=verified_domain(conditions,rate_source)
    needed = None if years is None else set(years)
    outside=set()
    if domain and domain['contract_end_year'] is not None:
        terminal=domain['contract_end_year']
        outside={y for y in needed or () if y>terminal}
        needed=set(range(1,terminal+1)) if needed is None else {y for y in needed if y<=terminal}
    if needed is not None and exit_year is not None:
        needed.add(exit_year)
    cash_values = snapshot.get('cash_values', [])
    if include_cash and cash_values and (conditions.table_key is None or conditions.table_key.startswith('numeric:')):
        from .numeric_illustration import cash_table_values
        result = cash_table_values(product_id, cash_values, effective, needed, exact_only=exact_only, rate_source=rate_source)
    elif exact_only:
        result = dict(product_id=product_id, table_keys=[], missing=[], rows=[],
                      gaps=['没有匹配条件的已发布基础现价原格'] if include_cash else [], status='partial')
    else:
        result = (_cash(product_id, rules, effective, lookup, needed, rate_source=rate_source) if include_cash else
                  dict(product_id=product_id, table_keys=[], missing=[], rows=[], gaps=[], status='partial'))
    if rate_source:
        result['rate_source'] = rate_source
    if rate_issue and not missing_rate:
        result['issue'] = rate_issue
    result.update(basic_amount=money(basic), annual_premium=money(premium) if not conditions.is_single else None,
                  conditions=conditions.model_dump(mode='json'))
    if conditions.is_single:
        result['single_premium'] = money(premium)
    result['gaps'].extend(gaps)
    if rates:
        result['missing'].extend(key for key in missing_rate if key not in result['missing'])
        if given_premium is None and conditions.basic_amount is None and not ({'basic_amount', premium_field} & set(result['missing'])):
            result['missing'].append(premium_field)
    if result['missing']:
        result['status'] = 'needs_conditions'
    reviewed = [(rule, *match) for rule in rules if supported(product_id, rule) and (match := binding(rule))]
    if reviewed and not conditions.is_single:
        result['assumptions'] = ['被保险人生存且合同持续有效', '按期足额交费，基本保额未变，无欠款、贷款及扣减']
        if needed is None or needed:
            apply_reviewed(result, reviewed, coords['age'], coords['payment_years'], premium, basic,
                           through_year=max(needed) if needed is not None else None)
    duration = coords['payment_years']
    if (duration and premium is not None and coords['age'] is not None
            and not rate_conditions_unmet(coords, rate_source, rate_issue, missing_rate)
            and (not conditions.is_single or rate_source)):
        end = coords.get('coverage_years',conditions._scenario_target_years) if conditions.is_single else duration
        if conditions.is_single and end is None and not conditions._scenario_whole_life:
            result['gaps'].append('target_contract_term_unverified')
        if not result['rows'] and end is not None:
            row_end=domain['contract_end_year'] if domain and domain['contract_end_year'] is not None else end
            result['rows'] = [dict(source_year=None, policy_year=y, attained_age=coords['age']+y,
                                   cash_value=None, benefit=None) for y in range(1, row_end+1)
                              if needed is None or y in needed]
        for row in result['rows']:
            year = row.get('policy_year', row['source_year'])
            if year > 0 and (not conditions.is_single or conditions._scenario_whole_life or end is not None and year <= end):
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
            year_end = conditions.exit_timing == 'year_end'
            addition_selected = (result.get('source', {}).get('table_type') in ADDITION_TABLE_TYPES
                                 or result.get('source', {}).get('cash_value_complete') is False)
            result['exit'] = dict(scenario=conditions.scenario, year=year,
                                  time='年末，已发生给付后' if year_end else '事件当日',
                                  amount=exit_row.get('cash_value' if surrender else 'death_benefit')
                                  if year_end and not addition_selected else None,
                                  quality=exit_row.get('quality') if year_end and surrender and not addition_selected else None)
            if not year_end:
                result['exit']['gap'] = '事件当日金额需合同确认，试算行按保单年度末列示'
            elif surrender and result['exit']['amount'] is not None:
                result['exit']['amount_kind'] = 'gross_cash_value'
            elif surrender and (basis_gap := result.get('source', {}).get('cash_value_basis', {}).get('gap')):
                result['exit']['gap'] = basis_gap
            elif surrender and result.get('source', {}).get('cash_value_complete') is False:
                result['exit']['gap'] = '所选表为现金价值组成，尚未核定全额退保口径'
    if needed is not None:
        result['rows'] = [row for row in result['rows'] if row.get('policy_year', row['source_year']) in needed]
    if domain:
        result['year_scope']={**domain,'source_policy_year_positions':result.get('source_policy_years',[]),'source_end_is_maturity':False}
    for year in sorted(outside):
        result['rows'].append(dict(policy_year=year,source_year=year,attained_age=conditions.age+year if conditions.age is not None else None,scope_status='outside_contract_term',cash_value=None,benefit=None,cumulative_benefit=None,death_benefit=None,premium=None,cumulative_premium=None))
    if outside:
        result.update(status='partial',issue='policy_year_outside_contract_term')
        result['rows'].sort(key=lambda row:row.get('policy_year',row.get('source_year')))
    return result


def _cash(product_id, rules, conditions, lookup, years, *, rate_source):
    tables = {}
    gaps = []
    for rule in rules:
        if rule['product_id'] != product_id:
            continue
        definition = rule['definition']
        if not supported(product_id, rule):
            gaps.append(f"公式 {rule['id']} 的审核或引用未通过")
            continue
        if is_cash_model(definition):
            for key, table in definition['tables'].items():
                if table.get('table_type') in ('现金价值', *ADDITION_TABLE_TYPES):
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
        if conditions.is_single and conditions.coverage_years is None and not conditions._scenario_whole_life:
            result['missing'].append('coverage_years')
    if conditions.age is None:
        result['missing'].append('age')
    if result['missing']:
        result['status'] = 'needs_conditions'
        return result
    if len(tables[key]) != 1:
        gaps.append('所选条件匹配多个公式版本')
        return result
    rule, table = tables[key][0]
    model = rule['definition']
    result['source'] = dict(formula_id=rule['id'], document_id=rule['document_id'],
                            page=table['page'], table_id=table['table_id'],
                            unit=table['unit'], parameter_sha256=rule['definition'].get('parameter_sha256'),
                            source_sha256=model.get('source_sha256'), table_type=table['table_type'],
                            timing=table.get('timing', 'year_end'))
    if 'source' in table:
        result['source']['evidence'] = table['source']
    ranges = table['domain'].get(str(conditions.age), [])
    blanks = table.get('blanks', {}).get(str(conditions.age), [])
    result['ages'] = sorted(int(age) for age in table['domain'])
    if not ranges and not blanks and (model.get('kind') != KIND or years is None):
        gaps.append('投保年龄超出现价模型已验证范围')
        return result
    field, basis_amount = cash_value_basis(model, table)
    scale = None
    if field:
        amount = getattr(conditions, field, None)
        basis_info = dict(input=field, amount=money(amount), table_unit_amount=str(basis_amount))
        result['source']['cash_value_basis'] = basis_info
        if field == 'annual_premium' and _legacy_single_table(model, key, table):
            basis_info.update(amount=None, status='unverified_payment_basis', gap=UNVERIFIED_PREMIUM_BASIS)
            gaps.append(UNVERIFIED_PREMIUM_BASIS)
        elif table.get('requires_rate') and rate_source is None:
            basis_info['status'] = 'same_version_rate_unavailable'
            gaps.append('该现价计量基数缺少同版已发布费率，保留表单位值')
        elif amount is None:
            result['missing'].append(field)
            result['status'] = 'needs_conditions'
        else:
            scale = amount / Decimal(basis_amount)
    else:
        gaps.append('现价表计量基数未识别')
    result['cash_value_domain'] = ranges
    if model.get('kind') == KIND and years is not None:
        selected_years = sorted(years)
    else:
        available = ranges + blanks
        first, last = min(lo for lo, _ in available), max(hi for _, hi in available)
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
        if 'status' in prediction:
            row['cash_value_status'] = prediction['status']
            if prediction['status'] != 'value':
                row['gap'] = '该年无已验证的现价'
                continue
        if 'original_cell' in prediction:
            row['original_cash_value_cell'] = prediction['original_cell']
        row.update(quality=prediction['quality'], source_value=str(prediction['value']),
                   source_absolute_tolerance=str(prediction['absolute_tolerance']),
                   relative_tolerance=str(prediction['relative_tolerance']))
        for name in ('derivation', 'estimated', 'boundary_age_method'):
            if name in prediction:
                row[name] = prediction[name]
        if scale is not None:
            row.update(cash_value=money(Decimal(str(prediction['value'])) * scale),
                       absolute_tolerance=money(Decimal(str(prediction['absolute_tolerance'])) * scale))
    return result
