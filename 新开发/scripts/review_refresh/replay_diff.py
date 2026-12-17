"""Coordinate-level diff. Full payloads live only in per-product gzip files."""
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from replay_run import OUT, OLD, PREVIEW, DEV, digest, encode, read, save, sha


def amount(c):
    value = (c.get("approximation") or {}).get("amount", c.get("amount"))
    if value is not None:
        try:
            return Decimal(str(value))
        except InvalidOperation:
            return value


def band(c):
    if c.get("category") == "axis":
        return "axis"
    if c.get("scenario")=="guaranteed" or c.get("category")=="guaranteed":
        return "guaranteed"
    if c.get("category") in ("non_guaranteed","total"):
        return "non_guaranteed" if c["category"]=="non_guaranteed" else "illustrated_total"
    return c.get("category","unspecified")


def indexed(items, fields):
    # Retain collisions (including main and rider tables with the same key).
    seen = Counter()
    result = {}
    for item in items:
        key = tuple(item.get(f) for f in fields)
        seen[key] += 1
        result[key+(seen[key],)] = item
    return result


def unpack(r):
    case = r.get("case",{})
    tables = indexed(case.get("tables",[]),["table_key","case_id"])
    coords = {}
    structure = {}
    groups = Counter()
    counts = Counter()
    gaps = Counter()
    pages = Counter()
    for i,(key,t) in enumerate(tables.items()):
        cols = indexed(t["columns"],["column_key"])
        rows = indexed(t["rows"],["year"])
        structure[key] = dict(position=i,columns=list(cols),years=list(rows))
        counts["tables"] += 1
        counts["rows"] += len(rows)
        counts["columns"] += len(cols)
        for year,row in rows.items():
            for (col,desc),v in zip(cols.items(),row["cells"],strict=True):
                coords[(key,year,col)] = (v,desc)
                counts["cells"] += 1
                groups[band(desc)] += 1
                if i==0:
                    counts["first_cells"] += 1
                if v.get("gap"):
                    counts["gaps"] += 1
                    if i==0:
                        counts["first_gaps"] += 1
                    gaps[str(v.get("reason") or v.get("status"))] += 1
                elif amount(v) is not None:
                    counts["amounts"] += 1
                elif v.get("value") is not None:
                    counts["labels"] += 1
                else:
                    counts[v.get("status") or "empty"] += 1
                if v.get("estimate"):
                    counts["estimates"] += 1
                orig = v.get("original") or {}
                page = (orig.get("location") or {}).get("page") if isinstance(orig,dict) else None
                if page:
                    pages[str(orig.get("source_ref"))+" p"+str(page)] += 1
    state = "tables" if coords else "empty"
    if r.get("error"):
        state = "rejected" if r["error"] in ("ValueError","ValidationError") else "exception"
    if "unsupported" in r:
        state = "unsupported"
    meta = {k:r[k] for k in ("error","message","location","unsupported","missing","issue","status","term") if r.get(k)}
    meta.update({k:case[k] for k in ("publication_status","guarantee_status","non_guaranteed_status","scenario_reason","dividend_option") if case.get(k)})
    return tables,structure,coords,dict(state=state,counts=counts,bands=groups,gaps=gaps,pages=pages,
                                        reference=r.get("trace",{}).get("reference"),**meta)


def select(obj,keys):
    return {k:obj[k] for k in keys if k in obj}


def changed_fields(a,b):
    return sorted(k for k in a.keys()|b.keys() if k not in a or k not in b or a[k]!=b[k] or type(a[k])!=type(b[k]))


def delta(a,b,ua,ub):
    ta,sa,ca,ma = ua
    tb,sb,cb,mb = ub
    counts = Counter()
    samples = defaultdict(list)
    by_column = defaultdict(Counter)
    def note(kind, address, x, y, col=None):
        counts[kind] += 1
        if col:
            by_column[str(col)][kind] += 1
        if len(samples[kind]) < 3:
            def show(v):
                raw=encode(v)
                return v if len(raw)<420 else dict(excerpt=raw.decode()[:150],sha256=digest(v))
            samples[kind].append(dict(at=address,before=show(x),after=show(y)))
    if ma["state"]=="unsupported":
        return dict(outcome="new_api",fields=a["unsupported"])
    if a==b:
        return dict(outcome="same",compared=len(ca))
    if ma["state"]!=mb["state"]:
        note("state","state",ma["state"],mb["state"])
    if not ca or not cb:
        if ca or cb:
            counts["lost_output" if ca else "new_output"]+=1
            counts["unpaired_before_cells"]+=len(ca)
            counts["unpaired_after_cells"]+=len(cb)
        note("response","non_table",ma,mb)
        return dict(outcome="no_pair",counts=counts,samples=samples)
    ac,bc=a["case"],b["case"]
    for k in changed_fields(a,b):
        if k!="case":
            kind="condition" if k in ("term","issue","missing") else "response"
            note(kind,k,a.get(k),b.get(k))
    for k in changed_fields(ac,bc):
        if k=="tables":
            continue
        if k in ("sources","evidence"):
            left,right=ac.get(k,{}),bc.get(k,{})
            for key in changed_fields(left,right):
                note(k,[k,key],left.get(key),right.get(key))
        else:
            kind = ("condition" if k in ("conditions","year_scope","dividend_option","accumulation_rate") else
                    "guarantee" if k in ("guarantee_status","non_guaranteed_status") else "case")
            note(kind,k,ac.get(k),bc.get(k))
    for key in sorted(ta.keys()|tb.keys(),key=str):
        if key not in ta or key not in tb:
            note("table",key,sa.get(key),sb.get(key))
            continue
        x,y=ta[key],tb[key]
        for k in changed_fields(sa[key],sb[key]):
            note("order" if k=="position" else k,key,sa[key][k],sb[key][k])
        for k in changed_fields(x,y):
            if k in ("rows","columns"):
                continue
            kind=("note" if k in ("footnotes","footnote_text","source_ref") else
                  "condition" if k=="conditions_match" else "table_meta")
            note(kind,[key,k],x.get(k),y.get(k))
        cx,cy=(indexed(t["columns"],["column_key"]) for t in (x,y))
        for col in sorted(cx.keys()&cy.keys(),key=str):
            for k in changed_fields(cx[col],cy[col]):
                kind="guarantee" if k in ("category","scenario") else "column_evidence" if k=="evidence_refs" else "column"
                note(kind,[key,col,k],cx[col].get(k),cy[col].get(k))
    for address,(x,desc) in ca.items():
        col = (address[0],address[2],band(desc))
        if address not in cb:
            note("removed",address,x,None,col)
            continue
        y,new_desc=cb[address]
        if x==y:
            continue
        counts["changed_cells"] += 1
        fields=changed_fields(x,y)
        if amount(x)!=amount(y):
            note("amount",address,amount(x),amount(y),col)
            counts["amount_"+band(desc)] += 1
            counts["amount_gained" if amount(x) is None else
                   "amount_lost" if amount(y) is None else "amount_to_amount"] += 1
        if bool(x.get("gap"))!=bool(y.get("gap")):
            note("gap",address,x.get("gap"),y.get("gap"),col)
        parts = {"value":["value"], "raw":["amount","calculated_amount","calculation","difference"],
                 "evidence_cell":["original","original_cell","source_ref","evidence_refs","display_origin"],
                 "status":["status","reason","missing_components","estimate"],"precision":["approximation"]}
        for kind,names in parts.items():
            delta_keys=set(fields)&set(names)
            if delta_keys:
                note(kind,address,select(x,delta_keys),select(y,delta_keys),col)
        other=set(fields)-set().union(*parts.values())-{"gap"}
        if other:
            note("other",address,select(x,other),select(y,other),col)
    for address,(y,desc) in cb.items():
        if address not in ca:
            note("added",address,None,y,(address[0],address[2],band(desc)))
    return dict(outcome="changed",compared=len(ca.keys()&cb.keys()),counts=counts,
                by_column=by_column,samples=samples)


def summarise(pid, src, candidate):
    stages=["release","current"]+(["candidate"] if candidate else [])
    records={s:read(OUT/s/f"{pid}.json.gz") for s in stages}
    tests=read(OUT/f"inputs/{pid}.json")
    for name,rec in records.items():
        stamp=rec["stamp"]
        assert stamp["inputs"]==sha(OUT/f"inputs/{pid}.json")
        assert stamp["code"]==digest(read(OUT/name/"code.json"))
        for dep,h in stamp["sources"].items():
            assert h==sha((candidate if name=="candidate" else OLD)/f"{dep}.json.gz")
    if candidate:
        assert records["candidate"]["stamp"]["code"]==records["current"]["stamp"]["code"]
    comparisons={"app":("release","current")}
    if candidate:
        comparisons.update(source=("current","candidate"),combined=("release","candidate"))
    diffs={k:Counter() for k in comparisons}
    count={s:Counter() for s in stages}
    rows=[]
    detail={}
    options={}
    for name,(a,b) in comparisons.items():
        options[name]=changed_fields(records[a]["options"],records[b]["options"])
    groups={}
    for t in tests:
        groups.setdefault(digest(t["request"]),[]).append(t["id"])
    for key,tags in groups.items():
        r={s:rec["results"][key] for s,rec in records.items()}
        info={s:unpack(v) for s,v in r.items()}
        row=dict(tags=tags,key=key)
        for s,v in info.items():
            row[s]=v[-1]
            count[s].update(v[-1]["counts"])
            count[s]["requests"]+=1
            count[s]["state_"+v[-1]["state"]]+=1
        detail[tags[0]]={}
        for name,(a,b) in comparisons.items():
            d=delta(r[a],r[b],info[a],info[b])
            detail[tags[0]][name]=d
            row[name]={k:v for k,v in d.items() if k not in ("samples","by_column")}
            diffs[name]["outcome_"+d["outcome"]]+=1
            diffs[name]["compared"]+=d.get("compared",0)
            diffs[name].update(d.get("counts",{}))
        rows.append(row)
    archive={}
    for s in stages:
        total=Counter()
        for t in tests:
            if t["id"].split("-")[0] not in ("archive","double"):
                continue
            rec=next(v[s] for v in rows if t["id"] in v["tags"])
            total["state_"+rec["state"]]+=1
            total.update(rec["counts"])
        archive[s]=total
    checks=records["release"]["acceptance"]
    review_path=PREVIEW/f"review-current/{pid}.json"
    review=[]
    for i,scenario in enumerate(read(review_path)["scenarios"]):
        key=digest(scenario["trialInputs"])
        actual=records["current"]["results"][key].get("case",{}).get("tables")
        review.append(dict(index=i,request_key=key,match=actual==scenario["tables"],
                           expected=digest(scenario["tables"]),actual=digest(actual)))
    assert len(review)==src["archive_count"]
    for name in comparisons:
        for row in rows:
            if any(tag.startswith(("archive-","double-")) for tag in row["tags"]):
                diffs[name]["archive_"+row[name]["outcome"]] += 1
                for k,n in row[name].get("counts",{}).items():
                    diffs[name]["archive_"+k]+=n
    summary=dict(id=pid,name=src["name"],archives=src["archive_count"],test_ids=len(tests),requests=len(groups),
                 options_changed=options,stages=count,archive_and_double=archive,diff=diffs,
                 seal_checks=sum(c["match"] for c in checks.values()),checks_run=len(checks),
                 review_matches=sum(c["match"] for c in review))
    return summary,dict(summary=summary,cases=rows,acceptance=checks,preview=review,
                        preview_file=sha(review_path)),detail


def report(ids,candidate):
    root=OUT/("replacement" if candidate else "control")
    if len(ids)!=31:
        root=root/"partial"
    src=read(OUT/"sources.json")
    totals=Counter()
    stages=defaultdict(Counter)
    diffs=defaultdict(Counter)
    archives=defaultdict(Counter)
    output=[]
    issues=[]
    lines=["# 31 款隔离换源对照" if candidate else "# 31 款旧源代码对照",
           "", "按唯一请求统计。原额与双倍档案单列，保留同一请求对应的全部场景编号。",
           "同一产品使用相同的旧源时，差异来自应用和引擎环境。换源差异只比较当前应用的前后输出。",
           "金额变化分为两侧均有金额、原无后有、原有后无。空表、拒绝和接口不支持单列。",
           "", "|产品|档案|请求|旧版全表摘要命中|可比格|双方有值且变动|新增金额|失去金额|缺项状态改变|新接口|未配对|",
           "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    focus="source" if candidate else "app"
    for pid in ids:
        s,c,d=summarise(pid,src["products"][str(pid)],candidate)
        output.append(s)
        save(root/f"{pid}.json",c)
        save(root/f"{pid}.diff.json.gz",d)
        for k in ("archives","requests","test_ids","seal_checks","checks_run","review_matches"):
            totals[k]+=s[k]
        for key,accum in (("stages",stages),("archive_and_double",archives),("diff",diffs)):
            for k,v in s[key].items():
                accum[k].update(v)
        v=s["diff"][focus]
        columns=["compared","amount_to_amount","amount_gained","amount_lost","gap","outcome_new_api","outcome_no_pair"]
        lines.append(f'|[#{pid}]({pid}.json)|{s["archives"]}|{s["requests"]}|{s["seal_checks"]}/2|'+
                     "|".join(str(v[k]) for k in columns)+"|")
        for item in c["cases"]:
            for stage in s["stages"]:
                state=item[stage]["state"]
                if state not in ("tables","unsupported") or item[stage]["counts"].get("gaps"):
                    issues.append(dict(pid=pid,tags=item["tags"],stage=stage,reason=item[stage]))
    common=diffs[focus]
    lines.extend(["",f'发布清单原额与双倍金额全表摘要命中 {totals["seal_checks"]}/{len(ids)*2}。'
                  f'当前应用旧源与 review-current 存档全表相同 {totals["review_matches"]}/{totals["archives"]}。',
                  f'共 {totals["requests"]} 个唯一请求。按坐标比较 {common["compared"]} 格。'
                  f'双方均有金额且变化 {common["amount_to_amount"]} 格，新增金额 {common["amount_gained"]} 格，'
                  f'失去金额 {common["amount_lost"]} 格。同一请求两侧都有表时，'
                  f'单侧新增 {common["added"]} 格，单侧消失 {common["removed"]} 格。'
                  f'另有 {common["new_output"]} 次从无表到有表，{common["lost_output"]} 次从有表到无表。',
                  "","## 已知限制","",
                  "- #162 和 #167 分别有 80 和 2 处原件井号。默认案例出表不代表这些单元可用。",
                  "- #217 缺同版主险条件，生命尊严金在缺依据的年度保留缺项。",
                  "- #265 的增额责任及累计口径、#363 的缺年与新条件金额仍需独立核证。",
                  "- 2% 是手工输入的累息率探针。0% 与 100% 是红利因子试算值。均不代表承诺值。",
                  "- 边界由首案性别的已登记基础费率中选取。部分轴只有案例覆盖，不据此推断完整投保范围。",
                  "- 摘要一致仅证明已测请求的相应输出可复现。换源后仍需核对原件、计价及适用条件。"])
    stages_used=list(stages)
    for name in stages_used:
        code=read(OUT/name/"code.json")
        for rel,h in code.items():
            assert sha(DEV/rel)==h, rel+" code drift"
    run=dict(summary=totals,stages=stages,archive_and_double=archives,diff=diffs,products=output,
             candidate_root=str(candidate) if candidate else None,source_manifest=sha(OUT/"sources.json"),
             code={s:sha(OUT/s/"code.json") for s in stages_used})
    save(root/"summary.json",run)
    save(root/"issues.json.gz",issues)
    (root/"README.md").write_text("\n".join(lines)+"\n",encoding="utf8")
    print(root,dict(totals),flush=True)
    if totals["seal_checks"]!=2*len(ids):
        raise SystemExit("release-03 acceptance discrepancy, see per-product acceptance")
    if any(x["state_exception"] for x in stages.values()):
        raise SystemExit("unexpected trial exception, see issues.json.gz")

