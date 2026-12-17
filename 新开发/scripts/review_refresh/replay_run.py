"""One batch per interpreter. Read sealed snapshots only, never start a server."""
from collections import defaultdict
from types import SimpleNamespace
from functools import lru_cache
import gc
import gzip
import hashlib
import json
from pathlib import Path
import sys
import time
import traceback

from replay_inputs import requests, supplements

DEV = Path(__file__).resolve().parents[2]
RUN = DEV / ".runtime"
OUT = RUN / "review-refresh-31/replay"
REL = RUN / "codex-cutover-20261212/release-03"
OLD = REL / "published"
PREVIEW = RUN / "illustration-review"
APP = DEV / "apps/illustration-review"
LINEAGE = RUN / "lineage-review-20261212"
ENGINE = "engine-7391c75630e41488b38e5fb4b30a3155ee33d418"
PRIORITY = [17,214,215,220,264]


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def encode(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":"), default=str).encode()


def digest(obj):
    return hashlib.sha256(encode(obj)).hexdigest()


def read(path):
    if path.suffix == ".gz":
        with gzip.open(path, "rb") as f:
            return json.load(f)
    return json.loads(path.read_bytes())


def save(path, obj):
    data = encode(obj)
    path.parent.mkdir(exist_ok=True, parents=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(gzip.compress(data, compresslevel=3, mtime=0) if path.suffix==".gz" else data)
    tmp.replace(path)


def install_cache():
    # Cache native observations for exactly one product. Preserve generator
    # order, missing entries and the pinned model's type-sensitive predicate.
    from baoxian_api.agent_runtime import numeric_table_model as model
    from baoxian_api import benefits
    validate = benefits.validate_registry
    validated = {}
    def validate_once(data):
        if id(data) not in validated:
            validated[id(data)] = validate(data), digest(data)
        return validated[id(data)][0]
    benefits.validate_registry = validate_once
    native = model.iter_observations
    cache = {}
    def observations(result, segment_id=None, *, conditions=None, offset=0, limit=None):
        if offset != 0 or limit is not None or (conditions is not None and not isinstance(conditions, dict)):
            yield from native(result,segment_id,conditions=conditions,offset=offset,limit=limit)
            return
        key = id(result)
        if key not in cache:
            cells = list(native(result))
            by_segment = defaultdict(list)
            for cell in cells:
                by_segment[cell["segment"]].append(cell)
            cache[key] = result, cells, by_segment, {}
        obj, cells, by_segment, matches = cache[key]
        assert obj is result
        if segment_id is not None:
            cells = by_segment.get(segment_id, ())
        if not conditions:
            yield from cells
            return
        query = (segment_id,tuple((k,type(v),v) for k,v in conditions.items()))
        if query not in matches:
            def valid(c):
                values = c["conditions"]
                return all(k in values and values[k]==v and type(values[k]) is type(v)
                           for k,v in conditions.items())
            matches[query] = list(filter(valid,cells))
        yield from matches[query]
    for name, module in list(sys.modules.items()):
        if name.startswith("baoxian_api.") and getattr(module,"iter_observations",None) is native:
            module.iter_observations = observations
    def clear():
        for obj, previous in validated.values():
            assert digest(obj) == previous, "registry changed during replay"
        validated.clear()
        cache.clear()
    return clear


def guard(event,args):
    if event in ("socket.connect","socket.bind","sqlite3.connect","subprocess.Popen"):
        raise RuntimeError("offline replay forbids " + event)


def prepare(pid,live):
    """Only options are needed to enumerate inputs. Load full data on a cache miss."""
    from dividend_methods import describe
    from payment_options import for_product
    with gzip.open(OLD/f"{pid}.json.gz","rt",encoding="utf8") as f:
        prefix = f.read(65536)
        assert prefix.startswith('{"options":')
        opts = json.JSONDecoder().raw_decode(prefix,len('{"options":'))[0]
    opts.update(paymentChoices=for_product(pid),dividendPolicy=describe(pid))
    scenarios = read(REL/f"data/{pid}.json")["scenarios"]
    tests = requests(pid,scenarios,SimpleNamespace(KEYS=live.KEYS,options=lambda _:opts))
    if pid in {115,162,165,167,214,264,268,315,415}:
        stored = OUT/f"registered/{pid}.json"
        path = OLD/f"{pid}.json.gz"
        if not stored.exists() or read(stored)["source"]!=sha(path):
            reg = read(path)["snapshot"]["full_illustration_registration"]["registration"]
            save(stored,dict(source=sha(path),conditions=[t["conditions"] for t in reg["tables"]]))
        tests = supplements(pid,tests,read(stored)["conditions"],opts,live.KEYS)
    return tests


def run(stage, root, ids, fast=True):
    sys.addaudithook(guard)
    release = stage == "release"
    app, runtime = (REL/"app",REL) if release else (APP,PREVIEW)
    engine = runtime/ENGINE
    assert engine.is_dir()
    sys.path.insert(0,str(app))
    import build
    build.OUTPUT = runtime
    build.COHORT = REL/"citations"
    hooks = {}
    if stage == "candidate":
        import evidence
        evidence.install()
        hooks = {p.name:sha(p) for p in Path(__file__).parent.glob("evidence*.py")}
        if root.parent.name == "candidate-final":
            import final_replay
            final_replay.install()
            for filename in ("fixaxis.py","fix167.py","final_replay.py","death415.py"):
                hooks[filename]=sha(Path(__file__).with_name(filename))
            hooks['167_cases']=sha(evidence.OUT.parent/'fix167/cases.json')
        for p in [evidence.OUT/"note_layouts.json", evidence.OUT/"20.excerpts.json",
                  *evidence.OUT.glob("*.notes.json")]:
            if p.exists():
                hooks[p.name]=sha(p)
    import live
    import baoxian_api.illustration_tools as api
    assert Path(live.__file__).parent == app and Path(api.__file__).is_relative_to(engine)
    seal = read(REL/"seal.json")
    manifest = read(REL/"manifest.json")["products"]
    assert sha(REL/"seal.json") == "dc40497a91b03754cea353e74138163587343dccc06df895af058aeb81c66b54"
    filemap = {p.relative_to(DEV).as_posix():sha(p) for p in
               [*app.glob("*.py"),*app.glob("*.json"),*engine.rglob("*.py")]}
    if release:
        for path,h in filemap.items():
            assert h==seal[(DEV/path).relative_to(REL).as_posix()], path
    clear = install_cache() if fast else lambda:None
    # Cyclic collections are expensive during materialization. Explicitly
    # collect between products, when their large object graphs are released.
    gc.disable()
    @lru_cache(maxsize=2)
    def record(pid):
        rec = read(root/f"{pid}.json.gz")
        s = rec["snapshot"]
        info = manifest[str(pid)]
        receipt = s["full_illustration_registration"]["receipt"]
        assert (s["product_id"],receipt["release_id"],receipt["id"]) == (pid,*live.TARGETS[pid][1:])
        if root==OLD:
            assert s["edition"]==info["edition"]
        for key in ("coefficient_artifacts","coefficient_artifact_issues"):
            if key in s:
                assert all(str(int(k))==k and int(k)>0 for k in s[key])
                s[key] = {int(k):v for k,v in s[key].items()}
        assert all(v is None or v["artifact_id"]==k for k,v in s.get("coefficient_artifacts",{}).items())
        return rec
    live.published_data = record
    live.snapshot = live.snapshot.__wrapped__
    live.connection = lambda *_: (_ for _ in ()).throw(RuntimeError("no database"))
    out = OUT/stage
    save(out/"code.json",filemap)
    for pid in ids:
        start = time.monotonic()
        clear()
        record.cache_clear()
        live.options.cache_clear()
        gc.collect()
        deps = [114,115] if pid in (114,115) else [pid]
        sources = {str(n):sha(root/f"{n}.json.gz") for n in deps}
        if root==OLD:
            assert all(h==seal[f"published/{n}.json.gz"] for n,h in sources.items())
        inputs = OUT/"inputs"/f"{pid}.json"
        if stage in ("current","prepare"):
            assert sha(REL/f"data/{pid}.json")==seal[f"data/{pid}.json"]
            tests = prepare(pid,live)
            if not inputs.exists() or read(inputs)!=tests:
                save(inputs,tests)
            if stage=="prepare":
                continue
        else:
            tests = read(inputs)
        stamp = dict(code=digest(filemap),sources=sources,inputs=sha(inputs),cache=fast)
        if hooks:
            stamp["candidate_hooks"] = hooks
        target = out/f"{pid}.json.gz"
        results = {}
        acceptance = {}
        if target.exists():
            prior=read(target)
            if prior["stamp"]==stamp:
                print(stage,pid,"reused",flush=True)
                continue
            if dict(prior["stamp"],inputs=stamp["inputs"])==stamp:
                active={digest(t["request"]) for t in tests}
                results={k:v for k,v in prior["results"].items() if k in active}
                acceptance={k:v for k,v in prior.get("acceptance",{}).items()
                            if any(t["id"]==k and t["request"]==c["request"] and v["expected"]==c["digest"]
                                   for t in tests for c in manifest[str(pid)]["checks"])}
            del prior
        for test in tests:
            req = test["request"]
            key = digest(req)
            if key in results:
                continue
            if release and "dividend_option" in req:
                results[key] = dict(unsupported=sorted(set(req)-live.KEYS-{"partner_basic_amount","dividend_factor"}))
                continue
            try:
                response = live.run_trial(pid,req)
                response["trace"].pop("elapsedMs",None)
                if release:
                    tables = response["case"]["tables"]
                    for check in manifest[str(pid)]["checks"]:
                        if check["request"] == req:
                            raw = json.dumps(tables,ensure_ascii=False,separators=(",",":")).encode()
                            h = hashlib.sha256(raw).hexdigest()
                            acceptance[test["id"]] = dict(actual=h, expected=check["digest"],
                                                          match=h==check["digest"] and len(tables)==check["tables"])
                results[key] = response
            except Exception as e:
                frame = traceback.extract_tb(e.__traceback__)[-1]
                results[key] = dict(error=type(e).__name__,message=str(e)[:600],
                                    location=f"{Path(frame.filename).name}:{frame.lineno}")
        rec = record(pid)["snapshot"]
        save(target,dict(id=pid,stamp=stamp,edition=rec["edition"],options=live.options(pid),results=results,
                         acceptance=acceptance))
        print(stage,pid,len(tests),len(results),sum("error" in r for r in results.values()),
              round(time.monotonic()-start,1),flush=True)
        del rec,results
    clear()
    for path,h in filemap.items():
        assert sha(DEV/path)==h, path+" changed during replay"


if __name__=="__main__":
    stage, root, *ids = sys.argv[1:]
    pids = list(map(int,ids)) or PRIORITY+sorted(set(map(int,read(REL/"manifest.json")["products"]))-set(PRIORITY))
    run(stage,Path(root).resolve(),pids,fast=stage!="uncached")
