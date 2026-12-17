"""Derive comparable requests from release archives and observed payment domains."""
from decimal import Decimal


def requests(pid, scenarios, live):
    opts = live.options(pid)
    policy = opts["dividendPolicy"]
    result = []

    def add(tag, req, i=0):
        result.append(dict(id=tag, archive=i, request=req))

    for i, sc in enumerate(scenarios):
        src = sc["conditions"]
        d = {k: v for k, v in src.items() if k in live.KEYS and v is not None}
        d["scenario_axes"] = {k: v for k, v in d.get("scenario_axes", {}).items() if k in opts["axes"]}
        if "annual_premium" in d or "single_premium" in d:
            d.pop("basic_amount", None)
        if d.get("payment_mode") == "single" or "single_premium" in d:
            d.pop("payment_years", None)
        if pid == 115:
            d["partner_basic_amount"] = "100000"  # audit_illustrations.request_for
        field = next(k for k in ("annual_premium", "single_premium", "basic_amount") if k in d)
        if opts["curve"]:
            add(f"direct-{i}", d, i)
            if pid==363 and src.get("dividend_method")=="paid_up":
                # The fixed purchase reference explicitly excludes curve mode.
                add(f"fixed-double-{i}",dict(d,**{field:str(Decimal(d[field])*2)}),i)
            d = dict(d, dividend_scenario_id=d.get("dividend_scenario_id") or
                     opts["defaultDividend"] or opts["dividends"][0]["id"], dividend_factor=100)
        comparison = d
        if pid==363 and src.get("dividend_method")=="paid_up":
            add(f"curve-conflict-{i}", d, i)
            add(f"curve-conflict-double-{i}",dict(d,**{field:str(Decimal(d[field])*2)}),i)
            comparison = {k:v for k,v in d.items() if k!="dividend_factor"}
        add(f"archive-{i}", comparison, i)
        add(f"double-{i}", dict(comparison, **{field: str(Decimal(d[field])*2)}), i)
        if i == 0:
            first = d
        if policy:
            method = src.get("dividend_method") or policy["default"]
            if method == "addition" and policy["distribution"] == "现金红利":
                method = "paid_up"
            if pid == 415 and not src.get("dividend_scenario_id"):
                method = policy["default"]
            add(f"refresh-{i}", dict(d, dividend_option=method), i)
            if pid==363 and method=="paid_up":
                add(f"method-double-{i}",dict(d,dividend_option=method,
                                            **{field:str(Decimal(d[field])*2)}),i)
        if pid == 114 and d.get("coverage_years", 0) + d["age"] == 75 and d.get("payment_years"):
            add(f"pair-{i}", dict(d, partner_basic_amount="100000"), i)
        if pid == 115:
            add("standalone", {k:v for k,v in d.items() if k != "partner_basic_amount"})
            add("partner-changed", dict(d, partner_basic_amount="200000"))

    if policy:
        add("zero-factor", dict(first, dividend_factor=0))
        for method in policy["methods"]:
            add("method-" + method["id"], dict(first, dividend_option=method["id"]))
            if method["id"] == "accumulate":
                add("interest-probe", dict(first, dividend_option="accumulate", accumulation_rate="2"))

    # Hold the archived axes fixed where possible. Choose domains by observed
    # age and term pairs, never infer all combinations from marginal ranges.
    rows = opts["paymentChoices"]
    merged = {**first, **first["scenario_axes"]}
    choices = [(row["axes"], int(t), ages) for row in rows
               if row["axes"].get("sex") == first["sex"] for t, ages in row["ages"].items()]
    choices.sort(key=lambda x: (sum(merged.get(k) != v for k,v in x[0].items()),
                                abs(x[1] - first.get("payment_years", 0))))
    def boundary(tag, choice, age):
        axes, pay, _ = choice
        others = {k:v for k,v in axes.items() if k in opts["axes"]}
        d = dict(first, age=age, scenario_axes={**first["scenario_axes"], **others},
                 payment_mode="annual" if pay else "single")
        if "coverage_years" in axes:
            d["coverage_years"] = axes["coverage_years"]
        elif "education_end_age" in axes:
            d["coverage_years"] = axes["education_end_age"] - age
        elif age != first["age"]:
            d.pop("coverage_years", None)  # let the app infer term when available
        if pay:
            d["payment_years"] = pay
            if "single_premium" in d:
                d["annual_premium"] = d.pop("single_premium")
        else:
            d.pop("payment_years", None)
            if "annual_premium" in d:
                d["single_premium"] = d.pop("annual_premium")
        add(tag, d)
    for key, fn in (("min", min), ("max", max)):
        term = fn(c[1] for c in choices)
        c = next(c for c in choices if c[1] == term)
        boundary("pay-" + key, c, min(c[2], key=lambda n: abs(n-first["age"])))
        age = fn(fn(c[2]) for c in choices)
        boundary("age-" + key, next(c for c in choices if age in c[2]), age)
    boundary("age-outside", choices[0], max(choices[0][2])+1)
    add("term-outside", dict(first, payment_years=max(c[1] for c in choices)+1))
    if first.get("coverage_years"):
        add("coverage-outside", dict(first, coverage_years=first["coverage_years"]+1))
    if pid == 415:
        domains = {kind:{(n,t):c for c in choices if c[0].get("payment_term_kind")==kind
                         for t in [c[1]] for n in c[2] if n+t==18}
                   for kind in ("fixed_years", "to_age18")}
        age, t = sorted(domains["fixed_years"].keys() & domains["to_age18"].keys())[0]
        for kind,domain in domains.items():
            boundary(kind, domain[age,t], age)
    for axis, contract in opts["axes"].items():
        if "frequency" in axis:
            for value in contract.get("allowed_values", []) if isinstance(contract,dict) else contract:
                if isinstance(value,str) and value != first["scenario_axes"].get(axis):
                    add(f"{axis}-{value}", dict(first,scenario_axes={**first["scenario_axes"],axis:value}))
    return result


def supplements(pid,tests,conditions,opts,keys):
    """Also exercise registered examples absent from archived requests."""
    def represented(c):
        for t in tests:
            q=t["request"]
            flat={**q, **q["scenario_axes"]}
            if all(flat.get(k)==v for k,v in c.items() if k not in
                   ("payment_mode","dividend_method","dividend_scenario","dividend_scenario_id")
                   and (k!="basic_amount" or not any(x in c for x in ("annual_premium","single_premium")))
                   and not (k=="payment_years" and v==0)):
                return True
        return False
    for i,c in enumerate(conditions):
        if represented(c):
            continue
        d={k:v for k,v in c.items() if k in keys and v is not None}
        axes={k:c[k] for k in opts["axes"] if k in c}
        if "education_end_age" in opts["axes"] and c.get("coverage_years"):
            axes["education_end_age"]=c["age"]+c["coverage_years"]
        if "payment_term_kind" in opts["axes"]:
            terms=[r["axes"]["payment_term_kind"] for r in opts["paymentChoices"]
                   if r["axes"].get("sex")==c["sex"] and c["age"] in r["ages"].get(str(c["payment_years"]),[])]
            if len(set(terms))!=1:
                raise ValueError(("payment term ambiguous",pid,i,terms))
            axes["payment_term_kind"]=terms[0]
        d["scenario_axes"]=axes
        if "annual_premium" in d or "single_premium" in d:
            d.pop("basic_amount",None)
        if "single_premium" in d or d.get("payment_mode")=="single":
            d.pop("payment_years",None)
        if pid==115:
            d["partner_basic_amount"]="100000"
        if opts["curve"]:
            refs=[r for r in opts["dividends"] if r["method"]==c.get("dividend_method")
                  and r.get("pay")==c.get("payment_years",0)]
            if len(refs)!=1:
                raise ValueError(("dividend reference ambiguous",pid,i,refs))
            d.update(dividend_scenario_id=refs[0]["id"],dividend_factor=100)
        tests.append(dict(id=f"registered-{i}",archive=None,request=d))
        if opts["curve"]:
            field=next(k for k in ("annual_premium","single_premium","basic_amount") if k in d)
            tests.append(dict(id=f"registered-double-{i}",archive=None,
                              request=dict(d,**{field:str(Decimal(d[field])*2)})))
    return tests

