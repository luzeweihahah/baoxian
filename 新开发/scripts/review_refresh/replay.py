"""Offline 31-product baseline and candidate replay. Run from 新开发/."""
import argparse
import subprocess
import sys

from replay_run import (APP, DEV, ENGINE, LINEAGE, OLD, OUT, PREVIEW, PRIORITY, REL,
                        digest, read, save, sha)


def check_sources():
    handoff = LINEAGE/"handoff-31"
    manifest = handoff/"manifest.json"
    assert sha(manifest) == "e84fb21c68d1f80f394c8970c2b52c5fab3c36fe76f6b1ccad9a5330c1aa9548"
    catalog = DEV/"verified-materials/batch50-20261212/catalog.json"
    verified = {p["id"]:p for p in read(catalog)["products"]}
    lineage = read(LINEAGE/"release-03-lineage.json")
    checks = read(LINEAGE/"brochure-checks.json")
    meta = read(manifest)
    assert meta["baseline"]==checks["checked_edition"]==lineage["checked_edition"]
    assert meta["baseline"]["sha256"]==sha(REL/"seal.json")==read(catalog)["active_edition"]
    seal = read(REL/"seal.json")
    for name,h in seal.items():
        if name=="manifest.json" or name.startswith(("published/","data/","citations/","app/",ENGINE+"/")):
            assert sha(REL/name)==h, name
    old = read(REL/"manifest.json")["products"]
    docs = {}
    for p in meta["products"]:
        pid = p["product_id"]
        info = old[str(pid)]
        check = next(x for x in checks["products"] if x["id"]==pid)
        l = next(x for x in lineage["products"] if x["id"]==pid)
        assert check["merged"]["status"]=="pass" and check["merged_sha256"]==sha(handoff/p["file"])==p["merged_sha256"]
        assert info["edition"]==l["edition"] and l["source_pdf_match"]==4
        document_map = {str(v["id"]):v["sha256"] for v in verified[pid]["documents"].values()}
        assert info["documents"]==document_map and document_map[str(p["document_id"])]==p["source_sha256"]
        cases = read(REL/f"data/{pid}.json")["scenarios"]
        current = read(PREVIEW/f"data/{pid}.json")["scenarios"]
        assert [s["conditions"] for s in cases]==[s["conditions"] for s in current]
        docs[str(pid)] = dict(name=l["name"],archive_count=len(cases),originals=document_map,
                             handoff=p,registered_issues=check["registered"].get("issue_counts",{}))
    assert len(docs)==31 and docs.keys()==old.keys()
    save(OUT/"sources.json",dict(products=docs,seal=sha(REL/"seal.json"),handoff=sha(manifest),
                                 catalog=sha(catalog)))
    return PRIORITY+sorted(set(map(int,docs))-set(PRIORITY))


def batch(stage, root, ids):
    subprocess.run([sys.executable,"-B","-X","utf8",str(DEV/"scripts/review_refresh/replay_run.py"),
                    stage,str(root),*map(str,ids)],cwd=DEV,check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate-root",type=type(OLD))
    parser.add_argument("--summarize-only",action="store_true")
    parser.add_argument("--products",type=int,nargs="+")
    args=parser.parse_args()
    ids=check_sources()
    if args.products:
        assert set(args.products)<=set(ids)
        ids=[n for n in ids if n in args.products]
    candidate=args.candidate_root.resolve() if args.candidate_root else None
    if candidate:
        for pid in set(ids)|({114,115} if {114,115}&set(ids) else set()):
            if not (candidate/f"{pid}.json.gz").is_file():
                raise FileNotFoundError(candidate/f"{pid}.json.gz")
    if not args.summarize_only:
        batch("current",OLD,ids)
        batch("release",OLD,ids)
        if candidate:
            batch("candidate",candidate,ids)
    from replay_diff import report
    report(ids,candidate)


if __name__=="__main__":
    main()
