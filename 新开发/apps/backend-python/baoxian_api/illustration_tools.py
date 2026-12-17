"""Read-only insurance calculations shared by Hermes and the direct HTTP tools."""

from decimal import Decimal, ROUND_HALF_UP
from functools import partial
from typing import Annotated, Literal, get_args

from pydantic import Field, ValidationError, model_validator

from .illustration import Conditions, RateConditions, illustration, money, rate_conditions_unmet, resolve_rate


Year = Annotated[int, Field(strict=True, ge=0, le=130)]
YearMetric = Literal['premium', 'cumulative_premium', 'benefit', 'cumulative_benefit', 'cash_value', 'death_benefit']
YEAR_METRICS = get_args(YearMetric)


class YearsInput(Conditions):
    years: list[Year] = Field(min_length=1, max_length=131, description='要查询的保单年度。可单独查询现价表第 0 年。')
    metrics: list[YearMetric] | None = Field(default=None, min_length=1, max_length=len(YEAR_METRICS),
                                           description='要查询的指标。省略时返回该年度已有的指标。')

    @model_validator(mode='after')
    def check_exit_year(self):
        if self.scenario == 'survival':
            if self.exit_year is not None:
                raise ValueError('exit_year 适用于退保或身故情景')
        elif self.exit_year is not None:
            if any(year > self.exit_year for year in self.years) or self.exit_year not in self.years:
                raise ValueError('退出年度须包含在查询年度中，查询年度不得晚于退出年度')
        elif len(set(self.years)) != 1:
            raise ValueError('查询多年前后值时须指定 exit_year，或使用 survival 查询各年度可用的金额')
        return self


CALCULATION_REPLY = (
    '报价或换算保费与保额用 calculate_insurance_premium。查一个或几个年度用 query_insurance_years，'
    '只传所问年度与指标。查退保金额用 cash_value，查身故用 death_benefit。'
    '询问一次退保或身故时指定情景，单个年度自动作为退出时点。'
    '询问年度内实际退保或身故金额时传 exit_timing=event_day。年末退保试算返回扣减前现价。'
    '仅在用户明确要求逐年完整演示时调用 insurance_illustration。'
    '用用户的条件和工具数值交代结果、计算口径及必要步骤。已给出趸交保费时直接采用。'
    '按问题需要展开相关条款、换算过程和结果含义。若查无对应年度或缺少输入，说明具体缺项。'
)


def _display_cash(amount):
    if amount is not None:
        return format(Decimal(amount).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP), 'f')


def _rate_conversion(result):
    rate = result.get('rate_source')
    if rate is None:
        return None
    conditions = result['conditions']
    premium = 'single_premium' if 'single_premium' in result else 'annual_premium'
    for given, derived in ((premium, 'basic_amount'), ('basic_amount', premium)):
        if conditions[given] is not None and conditions[derived] is None and result[derived] is not None:
            measure = rate['measure']
            return dict(given=given, given_amount=conditions[given], derived=derived, derived_amount=result[derived],
                        rate=rate['rate'], quantity=measure['quantity'], denominator=measure['denominator'],
                        per_amount=str(measure['basis']))


def calculate_premium(product_id, snapshot, data, _lookup):
    coords = data.rate_coordinates()
    premium_field = 'single_premium' if data.is_single else 'annual_premium'
    given_premium = getattr(data, premium_field)
    rates = snapshot['rates'] if isinstance(snapshot, dict) else []
    premium, basic, source, issue, missing = resolve_rate(product_id, rates, coords, given_premium, data.basic_amount)
    if given_premium is None and data.basic_amount is None:
        missing.append(f'basic_amount_or_{premium_field}')
    status = 'needs_conditions' if missing else 'partial' if issue else 'ok'
    duration = coords['payment_years']
    total = None
    if premium is not None and duration is not None and not rate_conditions_unmet(coords, source, issue, missing):
        total = money(premium * duration)
    output = dict(product_id=product_id, conditions=data.model_dump(mode='json'), status=status, missing=missing,
                  annual_premium=money(premium) if not data.is_single else None,
                  basic_amount=money(basic), total_premium=total,
                  issue=issue if not missing else None)
    if data.is_single:
        output['single_premium'] = money(premium)
    receipt = dict(output, display='focused', rows=[])
    if source:
        receipt['rate_source'] = source
    output['rate_conversion'] = _rate_conversion(receipt)
    return receipt, output


def _year(row):
    return row.get('policy_year', row.get('source_year'))


def _display_metrics(row, metrics):
    return {metric: _display_cash(row.get(metric)) if metric == 'cash_value' else row.get(metric)
            for metric in metrics}


def _display_exit(result):
    exit_result = result.get('exit')
    if exit_result:
        amount = exit_result['amount']
        return dict(exit_result, amount=_display_cash(amount) if exit_result['scenario'] == 'surrender' else amount)


def _year_calculation(result, include_cash, metrics):
    needed = set()
    basis = result.get('source', {}).get('cash_value_basis') if include_cash else None
    context = {}
    if basis:
        source = result['source']
        needed.add(basis['input'])
        values = []
        for row in result['rows']:
            if row.get('source_value') is None:
                continue
            value = dict(year=row['source_year'], amount=row['source_value'], quality=row['quality'])
            if 'original_cash_value_cell' in row:
                value['original_cell'] = row['original_cash_value_cell']
            values.append(value)
        context['cash_value'] = dict(basis=basis, available_years=result['cash_value_domain'], values_per_unit=values)
        context['cash_value'].update(**{key: source[key] for key in (
            'timing', 'table_type', 'unit', 'formula_id', 'document_id', 'source_sha256',
            'artifact_id', 'payload_sha256', 'layout_sha256', 'segment', 'cash_component') if key in source})
        statuses = [dict(year=row['source_year'], status=row['cash_value_status'])
                    for row in result['rows'] if row.get('cash_value_status') not in (None, 'value')]
        if statuses:
            context['cash_value']['unavailable_years'] = statuses
    elif include_cash and 'ages' in result:
        context['cash_value_ages'] = result['ages']
    if {'premium', 'cumulative_premium'}.intersection(metrics):
        needed.add('single_premium' if 'single_premium' in result else 'annual_premium')
    if {'benefit', 'cumulative_benefit'}.intersection(metrics):
        events = [dict(year=_year(row), title=event['title'], basis=event['basis'], ratio=event['ratio'],
                       amount=event['amount']) for row in result['rows'] for event in row.get('events', [])
                  if event['amount'] is not None]
        if events:
            context['benefit_events'] = events
            for event in events:
                needed.add('basic_amount' if event['basis'] == 'sum_assured' else 'annual_premium')
    if basis and basis['input'] == 'bonus_amount' and basis['amount'] is not None:
        context['bonus_amount'] = basis['amount']
    context.update({key: result[key] for key in ('annual_premium', 'single_premium', 'basic_amount')
                    if key in needed and result.get(key) is not None})
    conversion = _rate_conversion(result)
    if conversion and conversion['derived'] in needed:
        context['rate_conversion'] = conversion
    return context


def query_years(product_id, snapshot, data, lookup):
    years = list(dict.fromkeys(data.years))
    metrics = list(dict.fromkeys(data.metrics)) if data.metrics else YEAR_METRICS
    conditions = Conditions.model_validate(data.model_dump(exclude={'years', 'metrics'}))
    if conditions.scenario != 'survival' and conditions.exit_year is None:
        conditions = conditions.model_copy(update={'exit_year': years[0]})
    include_cash = 'cash_value' in metrics or conditions.scenario == 'surrender'
    result = illustration(product_id, snapshot, conditions, lookup, years=years, include_cash=include_cash)
    result['display'] = 'focused'
    by_year = {_year(row): row for row in result['rows']}
    rows = [dict(year=year, **_display_metrics(by_year.get(year, {}), metrics)) for year in years]
    available = [sum(row[metric] is not None for metric in metrics) for row in rows]
    complete = all(count == len(metrics) if data.metrics else count > 0 for count in available)
    status = 'ok' if complete else 'partial' if any(available) else 'needs_conditions' if result['missing'] else 'unavailable'
    output = dict(product_id=product_id, conditions=result['conditions'], status=status, missing=result['missing'],
                  years=years, metrics=list(metrics), rows=rows,
                  calculation=_year_calculation(result, include_cash, metrics))
    if 'issue' in result:
        output['issue'] = result['issue']
    if 'table_key' in result['missing']:
        output['table_keys'] = result['table_keys']
    exit_result = _display_exit(result)
    if exit_result:
        output['exit'] = exit_result
    return result, output


def full_illustration(product_id, snapshot, data, lookup):
    result = illustration(product_id, snapshot, data, lookup)
    result['display'] = 'full'
    rows = [dict(policy_year=_year(row), attained_age=row.get('attained_age'), **_display_metrics(row, YEAR_METRICS))
            for row in result['rows'] if (_year(row) or 0) > 0]
    output = dict(product_id=product_id, conditions=result['conditions'], status=result['status'],
                  missing=result['missing'], display='full', annual_premium=result.get('annual_premium'),
                  basic_amount=result.get('basic_amount'), assumptions=result.get('assumptions', []), rows=rows)
    if 'issue' in result:
        output['issue'] = result['issue']
    if data.is_single:
        output['single_premium'] = result.get('single_premium')
    if 'table_key' in result['missing']:
        output['table_keys'] = result['table_keys']
    if source := result.get('source'):
        output['cash_value_source'] = {key: source[key] for key in (
            'cash_value_basis', 'table_type', 'timing', 'unit', 'formula_id', 'document_id', 'source_sha256') if key in source}
    exit_result = _display_exit(result)
    if exit_result:
        output['exit'] = exit_result
    return result, output


def calculation_inputs(model, current, args):
    base = {key: value for key, value in current.items() if key not in ('scenario', 'exit_year', 'exit_timing')}
    if 'table_key' not in args and any(key in args and args[key] != base.get(key)
                                        for key in ('sex', 'payment_years', 'coverage_years', 'payment_mode', 'care_max_years')):
        base['table_key'] = None
    fields = ('annual_premium', 'single_premium', 'basic_amount')
    for given in fields:
        if args.get(given) is not None and args[given] != base.get(given):
            for other in fields:
                if other != given and other not in args:
                    base[other] = None
    data = model.model_validate({**{key: value for key, value in base.items() if key in model.model_fields}, **args})
    return base, data


def calculation_definitions(invoke):
    tools = (
        ('calculate_insurance_premium', '给定投保条件及基本保额或保费，按已发布费率换算保费和保额。',
         RateConditions, calculate_premium),
        ('query_insurance_years', '查询明确指定的保单年度和指标，返回每个年度的值及相关计算口径。',
         YearsInput, query_years),
        ('insurance_illustration', '生成完整逐年演示表和演示假设。仅在用户明确要求整表时调用。',
         Conditions, full_illustration),
    )

    def call(model, calculate, args):
        try:
            return invoke(model, calculate, args)
        except ValidationError as error:
            return dict(error='试算参数无效', details=error.errors(include_url=False, include_context=False, include_input=False))

    return [dict(schema=dict(name=name, description=description, parameters=model.model_json_schema()),
                 handler=partial(call, model, calculate)) for name, description, model, calculate in tools]
