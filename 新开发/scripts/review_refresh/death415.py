"""Optional review-only guard for #415. No change to normal.death or payment amounts."""
from functools import wraps

EDITION = '4fb300d0ce3f1574be7c604700d9a5e2deba98e0d56e6b836eafe22cbfe0f36a'
LAYOUTS = {
    'brochure': '1c3aea424fdccde4dbc9814b317b9b9f0327040865b372b6e7f1afe8440c7c0c',
    'clause': '1fb1acbc60a93af8f746fb9a3f63f050a6a208619949bf1efbd7537121619896',
}
PROJECTIONS = {
    'rates': 'a45b634c92de5df5d4b41ac651b1ff1018f4ea3a1cfbf0b82aefc3aa57d38d35',
    'cash_values': '179f5763145fb26d3c18d12091a3c951db849f6156c74951beb39c0dc4dba00d',
}
REASON = ('身故时现金价值口径待核。说明书第5页注5仅说明四项生存给付对应年末次日，'
          '条款第1页第五条和第4页第二十一条未明确该给付对身故时现金价值的影响。')
NOTE = '身故列普通试算按实交保费与年末表列现金价值取大。次日生存给付是否影响该比较结果尚待核实，可能改变金额的格子留缺。'


def _eligible(frozen, conditions):
    if (frozen.get('edition') != EDITION or conditions.get('scenario', 'survival') != 'survival'
            or conditions.get('exit_timing', 'year_end') != 'year_end' or conditions.get('exit_year') is not None):
        return False
    reg = frozen.get('full_illustration_registration', {}).get('registration', {})
    if any(reg.get('sources', {}).get(k, {}).get('layout_sha256') != v for k, v in LAYOUTS.items()):
        return False
    for k, digest in PROJECTIONS.items():
        assets = frozen.get(k, [])
        if len(assets) != 1 or assets[0].get('verified_mapping', {}).get('projection', {}).get('sha256') != digest:
            return False
    return any(t['table_key'] == 'case-1:page-4:table-0' and
               any(c['column_key'] == 'c06' and c['binding']['kind'] == 'unavailable' for c in t['columns'])
               for t in reg.get('tables', []))


def _review(table, inputs, display):
    keys = [c['column_key'] for c in table['columns']]
    if table['table_key'] != 'case-1:page-4:table-0' or not {'c03', 'c06'} <= set(keys):
        return
    flagged = False
    for row in table['rows']:
        death = row['cells'][keys.index('c06')]
        if death.get('gap') or death.get('status') != 'calculated':
            continue
        metric = inputs.get(row['year'], {}).get('guaranteed', {}).get('death_benefit', {})
        if metric.get('result_key') != 'normal.death':
            continue
        facts = metric.get('used_facts', {})
        paid, cash = (display._number(facts.get(k)) for k in ('paid', 'cash'))
        regular = row['cells'][keys.index('c03')]  # note 5 excludes maturity, cumulative benefits and dividends
        benefit = None if regular.get('gap') else display._number(regular)
        # Sensitivity only. Never use the alternative as a death amount or read a published amount.
        if benefit == 0 or (None not in (paid, cash, benefit) and benefit <= paid - cash):
            continue
        review = dict(status='unverified', gap=True, reason=REASON,
                      ordinary_comparison={'amount': death['amount'], 'result_key': 'normal.death'},
                      evidence_refs=['header-6', 'header-7', 'header-3', 'year-end', 'nextday'])
        if 'original' in death:
            review['original'] = death['original']
        death.clear()
        death.update(review)
        flagged = True
    if flagged:
        display._note(table, NOTE, 5)


def install():
    """Call after final_replay.install() in an isolated replay process."""
    import normal_display as display
    previous = display.complete_normal
    if getattr(previous, '_death415_review', False):
        return

    @wraps(previous)
    def complete(pid, case, data, frozen, raw, result, factor):
        value = previous(pid, case, data, frozen, raw, result, factor)
        if pid == 415 and _eligible(frozen, result.get('conditions', case.get('conditions', {}))):
            inputs = {r['policy_year']: r for r in result.get('rows', [])}
            for table in case.get('tables', []):
                _review(table, inputs, display)
        return value

    complete._death415_review = True
    display.complete_normal = complete
