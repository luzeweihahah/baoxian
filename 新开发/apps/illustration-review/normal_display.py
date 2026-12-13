"""Evidence-backed display completion; never changes the engine or its inputs."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


def _number(value):
    if isinstance(value, dict):
        # format_case may move a verified amount into approximation/calculated_amount.
        value = value.get('amount', value.get('approximation', {}).get('amount',
                         value.get('calculated_amount')))
    try:
        n = Decimal(str(value))
        return n if n.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def _rounded(value):
    return value.quantize(Decimal(1), rounding=ROUND_HALF_UP)


def _set(cell, value, formula, *, estimated=False):
    if value is None:
        return
    # Drop stale comparison/gap metadata: it describes the old, unavailable binding.
    original = cell.get('original')
    refs = cell.get('evidence_refs', [])
    cell.clear()
    cell.update(status='estimated' if estimated else 'calculated', amount=str(_rounded(value)),
                value=str(_rounded(value)), gap=False, formula=formula, evidence_refs=refs)
    if original:
        cell['original'] = original


def _restore(cell, matched):
    original = cell.get('original')
    if not matched or not original or _number(original) is None:
        return False
    refs = cell.get('evidence_refs', [])
    cell.clear()
    cell.update(original, original=dict(original), gap=False,
                display_origin='published_same_conditions', evidence_refs=refs)
    return True


def _gap(cell, reason):
    if cell.get('gap') or _number(cell) is None:
        cell.update(gap=True, status='missing_input', reason=reason)


def _metric(row, key):
    guaranteed = row.get('guaranteed', {})
    return _number(guaranteed.get(key, row.get(key)))


def _note(table, text, page, source_ref='brochure'):
    note = dict(text=text, page=page, source_ref=source_ref)
    notes = table.setdefault('footnote_text', [])
    if note not in notes:
        notes.append(note)


def _survival_rate(age, terminal):
    if age == terminal:
        return Decimal('.985')
    if 18 <= age <= 21:
        return Decimal('.3')
    if 22 <= age <= 24:
        return Decimal('.5')
    if terminal == 30 and 25 <= age <= 29:
        return Decimal('.8')
    return Decimal(0)


def _complete_265(table, rows, raw_rows, conditions, basic, factor):
    """Clause 1311 p6 and prospectus 1313 pp8–9; integer annual display sums."""
    axes = conditions.get('scenario_axes') or {}
    terminal = axes.get('coverage_to_age')
    plan = axes.get('plan')
    issue_age = conditions.get('age')
    if terminal not in (25, 30) or plan not in (1, 2) or issue_age is None or basic is None:
        return
    annual_g, annual_d = {}, {}
    previous_addition = {0: Decimal(0)}
    for year, cells in sorted(rows.items()):
        if 'cumulative_addition_d' in cells:
            previous_addition[year] = _number(cells['cumulative_addition_d'])
    for year, cells in sorted(rows.items()):
        row = raw_rows.get(year, {})
        age = issue_age + year
        rate = _survival_rate(age, terminal)
        paid = _metric(row, 'cumulative_premium')
        survival_g = basic * rate
        if age == terminal and plan == 2:
            survival_g = survival_g + paid if paid is not None else None
        # The published yearly guarantee is rounded before the running display sum.
        for key in ('annual_addition_g', 'cumulative_addition_g'):
            if key in cells:
                _set(cells[key], Decimal(0), '保证利益不含红利（说明书第8–9页）')
        if survival_g is not None:
            _set(cells['survival_g'], survival_g, '基本保额×年龄给付比例；方案二满期加已交保费（说明书第2–3页）')
            annual_g[year] = _number(cells['survival_g'])
        if all(y in annual_g for y in range(1, year + 1)):
            _set(cells['cumulative_survival_g'], sum(annual_g[y] for y in range(1, year + 1)),
                 '逐年累加已展示的整数生存金（说明书第8–9页）')
        prev = previous_addition.get(year if age == terminal else year - 1)
        addition_survival = Decimal(0) if not rate else prev * rate if prev is not None else None
        # In disclosure mode source totals remain source totals, never a curve estimate.
        for key in ('survival_d', 'cumulative_survival_d', 'published_cash_d', 'published_death_d'):
            if factor is None:
                _restore(cells[key], table.get('conditions_match'))
        if factor is not None and survival_g is not None and addition_survival is not None:
            _set(cells['survival_d'], survival_g + addition_survival,
                 '保证生存金＋上年累计增额×给付比例；满期用当年累计×98.5%（条款第6页）', estimated=True)
        if factor == 100:
            _restore(cells['survival_d'], table.get('conditions_match'))
        annual_d[year] = _number(cells['survival_d'])
        if factor is not None and all(annual_d.get(y) is not None for y in range(1, year + 1)):
            _set(cells['cumulative_survival_d'], sum(annual_d[y] for y in range(1, year + 1)),
                 '逐年累加已展示的整数生存金（说明书第8–9页）', estimated=True)
        cash = _metric(row, 'cash_value')
        published_cash = cash + survival_g if cash is not None and survival_g is not None else None
        if published_cash is not None:
            _set(cells['published_cash_g'], published_cash,
                 '年度末现价＋当年未领生存金（说明书第8–9页注4）')
        prior = sum(annual_g[y] for y in range(1, year)) if all(y in annual_g for y in range(1, year)) else None
        death = max(paid - prior, published_cash) if paid is not None and prior is not None and published_cash is not None else None
        if not _restore(cells['published_death_g'], table.get('conditions_match')):
            _set(cells['published_death_g'], death,
                 'max(已交保费－往年生存金，现价＋当年未领生存金)（说明书第3、8–9页）')
        for key in ('published_cash_g', 'published_death_g'):
            _gap(cells[key], '缺当前年度现价、已交保费或连续生存金，无法计算年度末未领取金额（说明书第3、8–9页）')
        addition_cash = _number(row.get('fixed_cash', {}).get('addition_cash_value'))
        if factor is not None and addition_cash is not None and addition_survival is not None:
            extra = addition_cash + addition_survival
            _set(cells['published_cash_d'], published_cash + extra if published_cash is not None else None,
                 '保证退保金＋增额现价＋当年增额生存金（条款第6页；说明书第8–9页注4）', estimated=True)
            _set(cells['published_death_d'], death + extra if death is not None else None,
                 '保证身故金＋增额现价＋当年未领增额生存金（条款第6页；说明书第8–9页注5）', estimated=True)
        if factor == 100:
            for key in ('published_cash_d', 'published_death_d'):
                _restore(cells[key], table.get('conditions_match'))
        for key in ('survival_d', 'cumulative_survival_d', 'published_cash_d', 'published_death_d'):
            _gap(cells[key], '缺连续年度增额或增额现价，无法合计含红利利益（条款第6页；说明书第8–9页）')
    _note(table, '各年度独立按表假设演示；退保、身故均含当年未领生存金。累计生存金逐年累加展示整数。增额生存金取上年累计，满期取当年累计。', 8)


def complete_normal(pid, case, data, frozen, raw, result, factor):
    """Post-process only the seven reviewed products, in place."""
    if pid not in {23, 115, 164, 217, 265, 363, 415}:
        return
    conditions = result.get('conditions', case.get('conditions', {}))
    if (conditions.get('scenario', 'survival') != 'survival' or
            conditions.get('exit_timing', 'year_end') != 'year_end' or conditions.get('exit_year') is not None):
        return
    raw_rows = {r.get('policy_year', r.get('source_year')): r for r in raw.get('rows', [])}
    result_rows = {r['policy_year']: r for r in result.get('rows', [])}
    # Curves write target addition cash into raw; guarantees are carried by either view.
    inputs = {y: {**result_rows.get(y, {}), **r} for y, r in raw_rows.items()}
    inputs.update({y:r for y,r in result_rows.items() if y not in inputs})
    basic = _number(result.get('basic_amount', raw.get('basic_amount')))
    issue_age = conditions.get('age')
    for table in case.get('tables', []):
        rows = {r['year']:dict(zip((c['column_key'] for c in table['columns']), r['cells'])) for r in table['rows']}
        if pid == 265:
            _complete_265(table, rows, inputs, conditions, basic, factor)
            continue
        for year, cells in rows.items():
            row = inputs.get(year, {})
            if pid == 23:
                if 'effective_amount' in cells and not _restore(cells['effective_amount'], table.get('conditions_match')):
                    _set(cells['effective_amount'], basic * Decimal('1.0175') ** (year - 1) if basic is not None else None,
                         '基本保额×1.0175^(保单年度－1)（说明书第2页）')
                    _gap(cells['effective_amount'], '缺当前条件基本保额，无法计算有效保额（说明书第2页）')
                # Before age 18, the ordinary death benefit has no premium multiplier.
                if issue_age is not None and issue_age + year - 1 < 18 and 'basic_death' in cells:
                    cash, paid = _metric(row, 'cash_value'), _metric(row, 'cumulative_premium')
                    _set(cells['basic_death'], max(cash, paid) if cash is not None and paid is not None else None,
                         '未满18周岁：max(已交保费，现价)（说明书第2页）')
                    _gap(cells['basic_death'], '缺当前年度现价或已交保费，无法计算未成年普通身故金（说明书第2页）')
                    # Brochure p.4, clause (1): before 18 the paid-up death benefit equals its cash value.
                    addition = cells.get('addition_death_d')
                    addition_cash = _number((row.get('fixed_cash') or {}).get('addition_cash_value'))
                    if addition is not None and addition_cash is not None and (addition.get('gap') or _number(addition) is None):
                        _set(addition, addition_cash, '未满18周岁，增额身故金等于累积交清增额现金价值（说明书第4页）',
                             estimated=factor is not None)
                        if estimate := cells.get('addition_cash_d',{}).get('estimate'):
                            addition['estimate'] = estimate
                        addition['formulaRef']='minor-addition'
                        addition['evidence_refs']=['minor-addition']
                        case.setdefault('evidence',{})['minor-addition'] = dict(
                            source_ref=table.get('source_ref','brochure'), page=4,
                            quote='被保险人未满18周岁的，本公司按被保险人身故或确定全残时累积交清增额基本保险金额对应的现金价值给付身故保险金或全残保险金，合同终止。')
                    # The table sums were rendered before the minor's ordinary amount was available.
                    if cash is not None and paid is not None:
                        for suffix in ('g','d'):
                            total = cells.get('total_death_'+suffix)
                            extra = cells.get('addition_death_'+suffix)
                            if total is None or not total.get('gap') or not extra or extra.get('gap'):
                                continue
                            benefit = addition_cash if suffix=='d' and addition_cash is not None else _number(extra)
                            if benefit is None:
                                benefit = _number((extra.get('approximation') or {}).get('exact'))
                            if benefit is not None:
                                _set(total, max(cash, paid) + benefit,
                                     '基础身故金＋对应情景增额身故金（说明书第2页及演示表）',
                                     estimated=suffix=='d' and factor is not None)
                                if extra.get('estimate'):
                                    total['estimate']=extra['estimate']
            elif pid in (115, 217):
                key = 'critical_illness' if pid == 115 else 'dignity'
                if key in cells and not _restore(cells[key], table.get('conditions_match')):
                    reason = ('缺同版同条件主险身故金额，重疾=max(基本保额，主附险身故之和)（说明书第2页）' if pid == 115 else
                              '缺同版同条件主险身故金额及现价，生命尊严=max(主险身故×50%，主险现价×50%＋附险现价)（说明书第3页）')
                    _gap(cells[key], reason)
            elif pid == 164:
                for key, cell in cells.items():
                    original = cell.get('original') or {}
                    dash = str(original.get('raw', original.get('value', ''))).strip() in ('-', '—', '–', '－')
                    # Dash is absence of payment, never a numeric zero. Its timing can
                    # also be established after changing premium/age for this term.
                    term = conditions.get('coverage_years')
                    applicable = (key == 'single_premium' and year > 1 or
                                  key == 'maturity' and term is not None and year < term or
                                  key == 'basic_cash' and term is not None and year == term or
                                  key in ('annual_cash_g', 'accumulated_cash_g'))
                    if (dash and table.get('conditions_match')) or applicable:
                        cell.clear()
                        cell.update(status='not_applicable', value='—', gap=False,
                                    reason='原表破折号表示无金额，不计作缺项（说明书第5页）')
            elif pid == 363 and 'traffic_extra' in cells:
                if issue_age is not None and basic is not None:
                    _set(cells['traffic_extra'], basic if 18 <= issue_age + year - 1 < 80 else Decimal(0),
                         '本年度到达年龄满18且未满80周岁：额外给付基本保额；假设符合交通意外条件（说明书第2、6页）')
            elif pid == 415 and 'c06' in cells:
                death = _metric(row, 'death_benefit')
                _set(cells['c06'], death, '普通年度身故结果：max(实交保费，身故现价)（说明书第1、5页）')
                _gap(cells['c06'], '缺普通年度身故结果所需的实交保费或现价（说明书第1页）')
        if pid == 23:
            _note(table, '有效保额=基本保额×1.0175^(年度－1)；未成年身故取已交保费与现价较大值。原案已披露有效保额保留原表取整值。', 2)
        elif pid == 363:
            _note(table, '交通工具意外列独立假设符合条款事故条件；本年度到达年龄=投保年龄＋年度－1，满18且未满80周岁额外给付基本保额（与第6页原表一致）。', 2)
        elif pid == 415:
            _note(table, '身故列使用当前条件的普通年度身故结果，与生存给付作为独立事件演示。', 1)
