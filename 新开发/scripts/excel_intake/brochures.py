"""Reference engine reads only original brochure bytes, then issue immutable pin and compare."""
from common import *
import gc,logging,time,traceback
logging.disable(logging.WARNING)
def encode(x):
    return json.dumps(x,ensure_ascii=False,sort_keys=True,allow_nan=False,separators=(',',':')).encode()
def freeze(i,version=''):
    from baoxian_api.independent_audit.source import rebuild
    src=input_file(i,'brochure')
    f=prod(i)/('brochure.'+version+'witness.json')
    rec=out/('witness-pins'+version.rstrip('.'))/(i+'.json')
    if rec.exists():
        check(sha(f)==read(rec)['pin'],'witness changed')
        return
    ref=rebuild(src.read_bytes())
    check(ref['source_sha256']==sha(src),'source mismatch')
    dump(f,ref)
    dump(rec,dict(source=sha(src),pin=sha(f),tables=len(ref['tables']),issues=len(ref['issues'])))
    print(i,len(ref['tables']),len(ref['issues']))
def score(i,version=''):
    from baoxian_api.independent_audit.compare import check_frozen
    from baoxian_api.independent_audit.repair import revise
    from baoxian_api.codex_ingestion import merge_revision
    from baoxian_api.codex_checks import check_text
    folder=prod(i)
    src=input_file(i,'brochure')
    prefix=version if version=='v3.' else ''
    rec=read(out/('witness-pins'+prefix.rstrip('.'))/(i+'.json'))
    ref=(folder/('brochure.'+prefix+'witness.json')).read_bytes()
    orig=gzip.decompress((folder/'brochure.layout.json.gz').read_bytes())
    check(rec['source']==sha(src),'source changed')
    before=check_frozen(ref,rec['pin'],orig)
    dump(folder/('brochure.'+version+'before.json'),before)
    if version:
        revision=read(folder/('brochure.'+version+'revision.json'))
    else:
        revision=revise(src.read_bytes(),orig)
        dump(folder/'brochure.revision.json',revision)
    rev=encode(revision)
    after=check_frozen(ref,rec['pin'],rev)
    dump(folder/('brochure.'+version+'after.json'),after)
    item=dict(status='review',before=before['status'],after=after['status'],counts=after['counts'],
              issues=after.get('issue_counts'),revision_issues=revision.get('revision_issues',[])[:4],source=rec['source'],reference=rec['pin'])
    if after['status']=='pass':
        try:
            body=merge_revision(orig,revision)
            witness=json.loads(ref)
            scopes={'tables':[[t['page'],t['facts'],t['paths']] for t in witness['tables']]}
            counts=check_text(witness,json.loads(body),'native',scopes)
            candidate=folder/('brochure.'+version+'merged.json')
            candidate.write_bytes(body)
            item.update(status='pass',merged=sha(candidate),counts=counts)
        except Exception as ex:
            item.update(merge_error=str(ex)[:220])
    dump(folder/('brochure.'+version+'audit.json'),item)
    print(i,item['status'],item['issues'])
if __name__=='__main__':
    phase=sys.argv[1]
    for i in (sys.argv[2:] or products()):
        if phase=='v3' and (prod(i)/'visual-reference.json').is_file():continue
        if phase=='score' and not (prod(i)/'brochure.layout.json.gz').exists():continue
        try:
            if phase=='freeze':freeze(i)
            elif phase=='freeze3':freeze(i,'v3.')
            else:score(i,'' if phase=='score' else phase+'.')
        except Exception as e:
            print(i,'error',type(e).__name__,str(e)[:160])
            dump(prod(i)/('brochure.'+phase+'-error.json'),dict(error=str(e)[:150],trace=traceback.format_exc()[-900:]))
        gc.collect()

