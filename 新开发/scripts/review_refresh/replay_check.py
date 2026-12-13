"""Independent native path spot check plus diff regression tests. No HTTP or storage access."""
from copy import deepcopy
import sys
from replay_run import APP, OUT, REL, digest, guard, read, save
from replay_diff import delta, unpack


def verify():
    sys.addaudithook(guard)
    sys.path.insert(0,str(APP))
    import refresh_cases
    import live
    refresh_cases.use_snapshots(REL)
    report={}
    for pid in (17,112,115):
        inputs=read(OUT/f"inputs/{pid}.json")
        req=next(t["request"] for t in inputs if t["id"]=="archive-0")
        response=live.run_trial(pid,req)
        response["trace"].pop("elapsedMs",None)
        old=read(OUT/f"current/{pid}.json.gz")["results"][digest(req)]
        assert digest(old)==digest(response), pid
        report[str(pid)]=dict(input=digest(req),uncached=digest(response),cached=digest(old))

    def compare(x,y):
        return delta(x,y,unpack(x),unpack(y))
    original=read(OUT/"current/17.json.gz")
    inputs=read(OUT/"inputs/17.json")
    req=next(t["request"] for t in inputs if t["id"]=="archive-0")
    a=original["results"][digest(req)]
    b=deepcopy(a)
    table=b["case"]["tables"][0]
    table["rows"].reverse()
    order=compare(a,b)
    assert order["counts"]["years"]==1 and not order["counts"]["changed_cells"]
    table["rows"].pop()
    assert compare(a,b)["counts"]["removed"]==len(table["columns"])
    c=deepcopy(a)
    table=c["case"]["tables"][0]
    table["columns"][0]["category"]="changed"
    table["rows"][0]["cells"][0]["gap"]=True
    table["rows"][0]["cells"][0]["amount"]="0"
    next(iter(c["case"]["evidence"].values()))["page"]=-1
    counts=compare(a,c)["counts"]
    assert all(counts[k]==1 for k in ("gap","amount_gained","guarantee","evidence"))
    save(OUT/"verification.json",dict(native=report,synthetic_diff="pass"))
    print("Native responses identical for",list(report),"and coordinate diff checks passed")


if __name__=="__main__":
    verify()
