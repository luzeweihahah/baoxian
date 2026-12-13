"""Mutation controls in memory. Do not write any mutation back to source or candidate."""
from common import *
from copy import deepcopy
from baoxian_api.independent_audit.compare import check_frozen
from baoxian_api.codex_checks import encode,digest
from baoxian_api.independent_audit.labels import value
def examine(i):
    f=prod(i)
    rec=read(f/'brochure.v3.audit.json')
    witness=(f/'brochure.v3.witness.json').read_bytes()
    ref=read(f/'brochure.v3.witness.json')
    layout=read(f/'brochure.v3.merged.json')
    check(rec['reference']==digest(witness) and rec['merged']==sha(f/'brochure.v3.merged.json'),i)
    def compare(candidate):
        return check_frozen(witness,rec['reference'],encode(candidate))
    check(compare(layout)['status']=='pass',i)
    idx=next(j for j,t in enumerate(layout['tables'])if 'illustration_review' in t)
    controls={}
    for reason in ('amount','condition','drop_segment'):
        example=deepcopy(layout)
        t=example['tables'][idx]
        rev=t['illustration_review']
        if reason=='amount':
            r=len(t['header_rows'])
            c=next(j for j,col in enumerate(t['grid'][r]) if j>=2 and value(col[0])[0]=='number')
            old=t['grid'][r][c][0]
            t['grid'][r][c][0]=str(value(old)[1]+1)
        if reason=='condition':
            # This alters what the candidate claims, not what the independent witness says.
            rev['context']['scenario_lines'].append('投保年龄129周岁')
        if reason=='drop_segment':example['tables'].pop(idx)
        score=compare(example)
        controls[reason]=dict(status=score['status'],issues=score.get('issue_counts'))
        check(score['status']!='pass',(i,reason))
    return dict(id=i,reference=rec['reference'],candidate=rec['merged'],controls=controls)
if __name__=='__main__':
    report=[]
    for i in products():
        if (prod(i)/'brochure.v3.audit.json').exists():
            report.append(examine(i))
    check(len(report)==43,'incomplete control coverage')
    dump(out/'negative-controls.json',report)
    print('controls rejected',sum(len(x['controls'])for x in report))

