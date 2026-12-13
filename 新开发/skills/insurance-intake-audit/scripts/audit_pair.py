"""Auxiliary comparison of pinned business-key streams. Never issues publication approval."""
from pathlib import Path
from hashlib import file_digest
import argparse,json
import keycheck as keys

def digest(path):
    with path.open('rb') as f:
        return file_digest(f,'sha256').hexdigest()
def audit(kind,reference,candidate,reference_sha,candidate_sha):
    if reference.samefile(candidate):raise ValueError('reference and candidate share the file')
    if digest(reference)!=reference_sha or digest(candidate)!=candidate_sha:raise ValueError('changed input')
    r,rb,rd,ri=keys.load(reference,kind)
    c,cb,cd,ci=keys.load(candidate,kind)
    a=keys.compare(r,c)
    b=keys.compare(rb,cb)
    controls=keys.controls(r,c,None)
    passed=bool(keys.passed(a) and (not b or keys.passed(b)) and not (rd or ri or cd or ci) and controls and all(controls.values()))
    return dict(kind=kind,reference=reference_sha,candidate=candidate_sha,
                numeric=a,other=b,duplicates=[len(rd),len(cd)],invalid=[len(ri),len(ci)],controls=controls,
                keys_and_page_only=passed,production_approved=False)
if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('kind',choices=['cash','rate'])
    parser.add_argument('reference',type=Path)
    parser.add_argument('candidate',type=Path)
    parser.add_argument('reference_sha')
    parser.add_argument('candidate_sha')
    args=parser.parse_args()
    report=audit(**vars(args))
    print(json.dumps(report,ensure_ascii=False))
    raise SystemExit(0 if report['keys_and_page_only'] else 2)

