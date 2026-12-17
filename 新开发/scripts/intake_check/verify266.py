"""Exercise the candidate with every eligible rate row using the ordinary business entry."""
from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import json
import re

from prepare266 import Preview, request, FILES
from reference266 import Reference, WORK, PID, SAMPLES, OUT, digest, read, save


def compact(text):
    return re.sub(r'\s+', '', text)


def actual_options(preview):
    rows = preview.live.options(PID)['paymentChoices']
    return [(x['axes']['sex'],age,int(n),x['axes']['coverage_to_age'])
            for x in rows for n,ages in x['ages'].items() for age in ages]


def verify_case(preview, ref, key, basic, premium=False):
    fields = request(key,basic)
    control = ref.expected(key,basic)
    if premium:
        del fields['basic_amount']
        fields['annual_premium' if key[2] else 'single_premium'] = str(control[1][2])
    result = preview.run_trial(PID,fields)
    case = result['case']
    end = key[3]
    source = SAMPLES[0 if end == 25 else 1]
    actual = key==source and basic==200000
    assert result['status']=='ok' and not result.get('missing') and not result.get('issue'), fields
    assert case['publication_status']==case['guarantee_status']=='complete'
    assert case['year_scope']['contract_end_year']==result['term']['years']==end-key[1]
    table, = case['tables']
    assert [row['year'] for row in table['rows']]==list(control)
    assert [col['label'] for col in table['columns']]==ref.headers[source]
    assert table['conditions_match']==actual and table['missing']==0
    assert [(n['page'],compact(n['text'])) for n in table['footnote_text']]==[
        (n['page'],compact(n['text'])) for n in ref.notes[source]]
    anchors = ref.pages['|'.join(map(str,key))]
    states = Counter()
    values = []
    matched = 0
    for row in table['rows']:
        y = row['year']
        output=[]
        for i,(cell,want) in enumerate(zip(row['cells'],control[y],strict=True)):
            assert not cell.get('display_origin') and not cell['gap']
            assert cell['status'] in ('calculated','valid_zero'), (key,y,i,cell['status'])
            states[cell['status']] += 1
            seen = Decimal(str((cell.get('approximation') or {}).get('amount',cell['value'])))
            expected = Decimal(want).quantize(Decimal('1'),rounding=ROUND_HALF_UP)
            assert seen==expected, (key,basic,y,i,str(seen),str(want))
            if actual and y in ref.printed[key]:
                assert seen==ref.printed[key][y][i]==Decimal(cell['original']['raw'])
                assert cell['original']['location']['column']==i
                matched+=1
            else:
                assert not cell.get('original')
            if 2 <= i <= 4:
                page = anchors[str(y) if i==4 else 'premium']
                doc = ref.docs['cash_value_table' if i==4 else 'rate_table']
                num=cell['original_cell']
                assert (num['document_id'],num['page'])==(doc['id'],page), (key,y,i)
            if i>=5:
                citation = case['evidence'][cell['formulaRef']]
                assert citation['page']==(2 if i==5 else 3)
                assert cell['formula'] and citation['source_ref']=='brochure'
                assert compact(citation['quote']) in compact(ref.brochure['pages'][citation['page']-1]['raw_text'])
            output.append(int(seen))
        values.append(output)
    if actual and not premium:
        archived=read(preview.item_path(PID))['scenarios'][SAMPLES.index(key)]
        assert table==archived['tables'][0]
    return dict(fields=fields, table=table['table_key'],rows=len(values),cells=sum(states.values()),
                states=dict(states),original=matched,trace=result['trace'],
                digest=sha256(json.dumps(values).encode()).hexdigest(),sample=values[0],
                age18=next((v for v in values if v[1]==18),None)),result


def negatives(preview):
    invalid = [request(k) for k in [('female',9,10,25),('male',13,5,25),('male',0,2,30),
                                   ('female',18,0,30),('male',10,3,26)]]
    invalid += [dict(request(SAMPLES[1]), scenario_axes={}),
                dict(request(SAMPLES[0]),coverage_years=30),
                dict(request(SAMPLES[0]),basic_amount='0')]
    report=[]
    for fields in invalid:
        try:
            r=preview.run_trial(PID,fields)
        except ValueError as e:
            reason=str(e)[:220]
        else:
            assert not r['case']['tables'] and r['status']!='ok', fields
            reason=r.get('issue') or r.get('missing')
        assert reason
        report.append(dict(request=fields,reason=reason))
    return report


def main():
    ref = Reference()
    preview = Preview(WORK)
    assert preview.search('中邮附加小魁星')[0]['id']==PID
    assert len(preview.catalog)==len(read(preview.base/'data/catalog.json'))+1
    for doc in ref.docs.values():
        assert digest(FILES/f"originals/{doc['id']}.pdf")==doc['sha256']
    assert Counter(actual_options(preview))==Counter(ref.rates.keys())
    assert not any(r['differences'] for r in ref.baseline()['original'])
    roll=[]
    for i,key in enumerate(ref.rates,1):
        item,result=verify_case(preview,ref,key,200000)
        roll.append(item)
        if i%25==0:
            print('checked',i,flush=True)
    extras=[]
    for key in [*SAMPLES, ('female',8,10,30),('female',17,3,30),('male',12,5,25)]:
        for premium,basic in [(False,123456),(True,300000)]:
            item,result=verify_case(preview,ref,key,basic,premium)
            extras.append(item)
            if key==('female',8,10,30) and premium:
                save(OUT/'custom.json',dict(fields=item['fields'],result=result))
    negative=negatives(preview)
    assert len(roll)==222 and sum(r['rows'] for r in roll)==4650
    assert sum(r['original'] for r in roll)==328
    assert digest(preview.path)==preview.spec['snapshot_sha256']
    save(OUT/'tests.json',dict(registered=roll,changed=extras,invalid=negative))
    report=dict(product=PID,base=preview.spec['base'],candidate=digest(preview.path),catalog=len(preview.catalog),
                archive=digest(preview.item_path(PID)),original=sum(i['original'] for i in roll),
                gaps=0,differences=0,invalid_rejected=len(negative),
                disjoint_trials=[dict(test=group,trials=len(items),rows=sum(i['rows'] for i in items),
                                      cells=sum(i['cells'] for i in items)) for group,items in
                                  [('rate_rows',roll),('changes',extras)]],
                samples=[t for t in roll if t['original']]+[extras[5]])
    save(OUT/'acceptance.json',report)
    print({k:v for k,v in report.items() if k not in ('samples','base','archive')})

if __name__=='__main__':
    main()
