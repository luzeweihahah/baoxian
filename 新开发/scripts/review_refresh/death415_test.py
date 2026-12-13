"""Offline evidence check and before/after replay. Run as a script from 新开发."""
import json
import sys
from collections import Counter
from decimal import Decimal as D

import death415
import final_replay
import numeric
import numeric_source
import replay_run as rr


def assets(docs, kind):
    path = numeric.BATCH / docs[kind]['revisions'][-1]
    rows = list(numeric_source.source_cells(415, kind == 'cash_value_table', path, {}))
    values = {key: (D(amount), loc) for key, amount, loc in rows}
    assert len(rows) == len(values)
    return values


def evidence(snapshot, docs):
    import pypdfium2 as pdf
    reg = snapshot['full_illustration_registration']['registration']
    assert death415._eligible(snapshot, {})
    assert not death415._eligible(dict(snapshot, edition='other'), {})
    assert not death415._eligible(snapshot, {'scenario': 'death'})
    assert not death415._eligible(snapshot, {'exit_year': 18})
    assert not death415._eligible(snapshot, {'exit_timing': 'year_start'})
    for k, digest in death415.LAYOUTS.items():
        assert rr.sha(numeric.ROOT / reg['sources'][k]['layout_key']) == digest
    sources = {'clause': reg['sources']['clause'], 'prospectus': reg['sources']['brochure'],
               'rate_table': snapshot['rates'][0]['source'], 'cash_value_table': snapshot['cash_values'][0]['source']}
    pages, proof = {}, {}
    for k, source in sources.items():
        meta = docs[k]
        path = numeric.BATCH / meta['pdf']
        assert source['document_id'] == meta['id']
        assert rr.sha(path) == source['source_sha256'] == meta['sha256']
        with pdf.PdfDocument(str(path)) as doc:
            pages[k] = [''.join(p.get_textpage().get_text_bounded().split()) for p in doc]
        proof[k] = dict(id=meta['id'], pdf=meta['pdf'], pages=len(pages[k]),
                        sha256=meta['sha256'], layout_sha256=source['layout_sha256'])
        if 'revisions' in meta:
            proof[k]['revision'] = meta['revisions'][-1]
            proof[k]['revision_sha256'] = rr.sha(numeric.BATCH / meta['revisions'][-1])
    clause, book = pages['clause'], pages['prospectus']
    assert '与被保险人身故时的现金价值二者之较大者给付身故保险金' in clause[0]
    assert '保单年度末的现金价值会在保险合同上载明' in clause[3]
    assert '保单周年日前一日24时止的期间为一个保单年度' in clause[4]
    assert '年交保险费1万元，基本保险金额18660元' in book[3]
    assert '其他均为保单年度末数值' in book[4]
    assert '成长关爱金、成人祝贺金、教育深造金、立业保险金演示数值为该保单年度末次日相关利益' in book[4]
    assert '2075999801174154818663201' in pages['rate_table'][0]
    cv = pages['cash_value_table']
    assert len(cv) == 54 and '男0（须出生满7日）10年188547' in cv[19]
    assert '男0（须出生满7日）一次交清51000' in cv[0]
    for page in (pages['rate_table'][0], cv[0]):
        assert '一次交清或年交保险费：1000元' in page
    words = ['死亡', '身故', '生存', '次日', '给付', '领取', '含', '扣除']
    proof['cash_value_table']['text_hits'] = {w: sum(p.count(w) for p in cv) for w in words}
    assert not any(proof['cash_value_table']['text_hits'].values())
    table = rr.read(numeric.ROOT / sources['prospectus']['layout_key'])['tables'][0]
    assert table['page'] == 4 and table['header_rows'] == [0, 1]
    rows = [[cell[0] for cell in row] for row in table['grid'][2:]]
    assert len(rows) == 15 and all(''.join(row) in book[3] for row in rows)
    proof['prospectus']['table_id'] = table['table_id']
    return proof, rows


def payout_rate(age, year):
    a = age + year
    if year >= 5 and a <= 17:
        return D('0.05')
    if a == 18:
        return D('0.50')+D('0.30')
    if 19 <= a <= 24:
        return D('0.30')
    if a == 25:
        return D('0.50')
    return D(0)


def sensitivity(rows, rates, cash):
    # Competing interpretations are diagnostics only. None is passed into live.
    checks = []
    for row_index, row in enumerate(rows, 2):
        year = int(row[0])
        paid, benefit, maturity, original, cv = (D(row[i]) for i in (2, 3, 5, 6, 7))
        assert paid == min(10, year) * 10000
        assert cv == cash['cash', 0, 'male', 10, year, 'fixed_years'][0] * 10
        assert benefit == payout_rate(0, year) * rates['rate', 0, 'male', 10, None, 'fixed_years'][0] * 10
        normal = max(paid, cv)
        all_regular = max(paid, cv + benefit)
        adult_only = max(paid, cv + benefit) if year >= 18 else normal
        assert all_regular == adult_only == original
        checks.append(dict(row=row_index, year=year, paid=paid, next_day=benefit, maturity=maturity,
                           cv=cv, original=original, ordinary=normal, all_regular=all_regular,
                           adult_only=adult_only, including_maturity=max(paid, cv + benefit + maturity)))
    assert [r['year'] for r in checks if r['ordinary'] != r['original']] == [18]
    assert checks[-1]['including_maturity'] == 111960 != checks[-1]['original']
    sensitive, growth, keys = set(), set(), set()
    ages = Counter()
    for (_, age, sex, term, year, kind), (cv, _) in cash.items():
        key = ('rate', age, sex, term, None, kind)
        keys.add(key)
        paid = (min(year, term) if term else 1) * 1000
        benefit = rates[key][0] * payout_rate(age, year)
        if max(paid, cv + benefit) > max(paid, cv):
            sensitive.add(key)
            ages[age + year] += 1
            if age + year <= 17:
                growth.add(key)
    assert keys == rates.keys() and len(keys) == 190 and len(cash) == 4502
    return dict(published=checks, combinations=len(keys), cells=len(cash), sensitive_combinations=len(sensitive),
                sensitive_rows=sum(ages.values()), by_anniversary_age=dict(sorted(ages.items())),
                growth_combinations=len(growth), growth_rows=sum(n for a, n in ages.items() if a <= 17),
                rate_source=rates['rate', 0, 'male', 10, None, 'fixed_years'],
                cv_source=cash['cash', 0, 'male', 10, 18, 'fixed_years'])


def trials(live, requests, rates, cash):
    import normal_display
    queries = {k: requests[k] for k in ('registered-0', 'registered-double-0', 'pay-min', 'fixed_years',
                                        'to_age18', 'age-max', 'method-cash')}
    queries['single-1000'] = dict(requests['pay-min'], age=0, sex='male', coverage_years=30, single_premium='1000')
    before = {k: live.run_trial(415, q) for k, q in queries.items()}
    death415.install()
    installed = normal_display.complete_normal
    death415.install()
    assert installed is normal_display.complete_normal
    results = {}
    for k, q in queries.items():
        response = live.run_trial(415, q)
        old = before[k]['case']['tables'][0]
        new = response['case']['tables'][0]
        assert old['columns'] == new['columns']
        age, sex, term = q['age'], q['sex'], q.get('payment_years', 0)
        kind = q['scenario_axes']['payment_term_kind']
        premium = D(q.get('single_premium') or q['annual_premium'])
        basic = rates['rate', age, sex, term, None, kind][0] * premium / 1000
        flagged = []
        assert len(old['rows']) == len(new['rows']) == 30 - age
        for a, b in zip(old['rows'], new['rows']):
            year = a['year']
            assert year == b['year']
            assert a['cells'][:6] == b['cells'][:6] and a['cells'][7:] == b['cells'][7:]
            prev, now = a['cells'][6], b['cells'][6]
            paid = premium * (min(term, year) if term else 1)
            cv = cash['cash', age, sex, term, year, kind][0] * premium / 1000
            benefit = basic * payout_rate(age, year)
            assert D(a['cells'][3]['amount']) == benefit, (k, year, a['cells'][3], benefit)
            assert D(prev['amount']) == max(paid, cv)
            if max(paid, cv + benefit) == max(paid, cv):
                assert prev == now
                continue
            assert now['gap'] and now['status'] == 'unverified'
            assert now['reason'] == death415.REASON and now['ordinary_comparison']['amount'] == prev['amount']
            assert not {'value', 'amount', 'approximation', 'formula', 'calculated_amount'}.intersection(now)
            assert now.get('original') == prev.get('original')
            if k == 'registered-0':
                assert now['original']['amount'] == '100398' and prev['amount'] == '100000'
            else:
                assert 'original' not in now
            flagged.append(year)
        assert new['missing'] == old['missing'] + len(flagged)
        assert response['case']['publication_status'] == ('partial' if flagged else before[k]['case']['publication_status'])
        assert sum(n['text'] == death415.NOTE for n in new['footnote_text']) == bool(flagged)
        results[k] = dict(request=q, years=len(new['rows']), flagged=flagged, status=response['status'])
    assert results['registered-0']['flagged'] == results['registered-double-0']['flagged'] == [18]
    assert results['single-1000']['flagged'] == list(range(5, 19))
    assert rates['rate', 0, 'male', 0, None, 'single'][0] * payout_rate(0, 5) == D('10.35')
    return results


def main():
    if not __debug__:
        raise RuntimeError('Assertions required')
    sys.addaudithook(rr.guard)
    sys.path.insert(0, str(rr.APP))
    import build
    build.OUTPUT = rr.PREVIEW
    build.COHORT = rr.REL / 'citations'
    final_replay.install(review_timing=False)
    import refresh_cases, live
    root = final_replay.CANDIDATE
    refresh_cases.use_snapshots(root)
    snapshot = live.snapshot(415)
    docs = next(p['documents'] for p in rr.read(numeric.BATCH / 'catalog.json')['products'] if p['id'] == 415)
    proof, rows = evidence(snapshot, docs)
    rates = assets(docs, 'rate_table')
    cash = assets(docs, 'cash_value_table')
    inputs = root.parent / 'replay-final/inputs/415.json'
    report = dict(product_id=415, decision='unverified', edition=snapshot['edition'],
                  snapshot_sha256=rr.sha(root / 'published/415.json.gz'), inputs_sha256=rr.sha(inputs),
                  sources=proof, sensitivity=sensitivity(rows, rates, cash),
                  trials=trials(live, {t['id']: t['request'] for t in rr.read(inputs)}, rates, cash))
    output = root.parent / 'death415'
    output.mkdir(exist_ok=True)
    (output / 'report.json').write_text(json.dumps(report, default=str, indent=2, ensure_ascii=False) + '\n',
                                        encoding='utf-8')
    print({k: v for k, v in report['sensitivity'].items() if k != 'published'})
    print({k: v['flagged'] for k, v in report['trials'].items()})


if __name__ == '__main__':
    main()
