"""Check that the current independent comparison still accepts the preserved cohort."""
from common import *
from baoxian_api.codex_checks import check_text,encode,digest
from baoxian_api.codex_ingestion import merge_revision
s=dev/'verified-materials/batch50-20261212'
byid={str(p['documents']['prospectus']['id']):p['documents']['prospectus']for p in read(s/'catalog.json')['products']}
checks=[]
for r in read(s/'brochure-regression.json')['documents']:
    key=str(r['id'])
    pic=r['mode']=='picture'
    orig=(s/byid[key]['layout']).read_bytes()
    w=read(s/(f'image-independent-v1/{key}.witness.json'if pic else f'independent-audit-release-v2/{key}.ref.json'))
    revision=read(s/(f'image-independent-v1/{key}.candidate.json' if pic else f'independent-audit-release-v2/{key}.revision.json'))
    merged=merge_revision(orig,revision)
    check(digest(encode(w))==r['reference_sha256'] and digest(merged)==r['merged_sha256'],key)
    meaning={'tables':[[t['page'],t['case' if pic else 'facts'],t['paths']]for t in w['tables']]}
    try:
        score=check_text(w,json.loads(merged),r['mode'],meaning)
        checks.append(dict(id=key,ok=score==r['counts']))
    except Exception as e:
        checks.append(dict(id=key,ok=False,reason=str(e)[:250]))
dump(out/'prior-regression.json',checks)
print(len(checks),[r for r in checks if not r['ok']])

