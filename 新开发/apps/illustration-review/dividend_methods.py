"""说明书红利方式与当前试算展示。只修改本次返回的 case。"""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
from pathlib import Path

_ANNUAL = json.loads(Path(__file__).with_name('annual_rates.json').read_bytes())

def rate_rule(pid):
    data = _ANNUAL.get(str(pid))
    if not data:return {}
    if data['documentId'] != _DESC[pid][0]:raise ValueError('红利资料与产品不符')
    return dict(rateMode=data['rateMode'],rate=data['rate'],ratePage=data.get('ratePage'),
                rateSource={'disclosed':'说明书演示假设','implied':'依据同版披露余额推算','assumption':'试算假设'}[data['rateMode']])


_LABEL = dict(cash="现金领取", accumulate="累积生息", offset="抵交保险费",
              paid_up="购买交清增额保险", addition="增额红利（增加身故或全残给付）")
# 说明书文档、页码、分配/领取原文、实现方式、初选。初选来源在 describe 中单列。
_PA = "红利分配方式：现金红利，也就是直接以现金的形式将盈余分配给您"
_TK = "本产品红利分配方式为现金红利，即直接以现金的形式将盈余分配给投保人"
_XH = "本产品采用现金红利方式进行红利分配。您在投保时可选择以下任何一种红利领取方式"
_TP = "本产品的红利分配方式为现金红利方式"
_DESC = {
    16: (50,3,"本产品可选择的现金红利实现方式有：直接领取、抵付保险费、储存于本公司或者其他方式","cash offset","cash"),
    17: (241,3,_TP,"cash accumulate paid_up","paid_up"),
    20: (202,1,"本产品的红利分配方式为增额红利，增额红利的给付形式为增加身故或全残给付","addition","addition"),
    23: (265,3,_TP,"accumulate paid_up","accumulate"),
    164: (634,4,"产品红利的分配方式为现金红利，无终了红利","accumulate","accumulate"),
    214: (839,3,_PA,"accumulate offset paid_up","accumulate"),
    215: (849,3,_PA,"accumulate offset","accumulate"),
    220: (906,3,_PA,"accumulate offset","accumulate"),
    264: (1406,5,"本产品采用现金红利的方式进行红利分配","paid_up","paid_up"),
    265: (1313,5,"本产品采用现金红利的方式进行红利分配","paid_up accumulate cash","paid_up"),
    360: (913,3,_TK,"cash accumulate offset paid_up","cash"),
    363: (954,4,_TK,"cash accumulate offset paid_up","cash"),
    364: (959,4,_TK,"cash accumulate offset","accumulate"),
    411: (1357,3,_XH,"accumulate paid_up","paid_up"),
    412: (1361,3,_XH,"accumulate paid_up","paid_up"),
    415: (1432,3,_XH,"cash accumulate","accumulate"),
}


def describe(pid):
    if pid not in _DESC:
        return None
    doc,page,quote,choices,default = _DESC[pid]
    labels = dict(_LABEL)
    if pid == 16:
        labels.update(cash="直接领取", offset="抵付保险费")
    if pid in (17,23):
        labels["paid_up"] = "购买交清保额"
    methods = []
    for key in choices.split():
        item = dict(id=key, label=labels[key], page=4 if pid==23 and key=="paid_up" else page,
                    quote=labels[key] if key!="addition" else quote)
        if key=="offset":
            item.update(requiresFuturePremium=True,
                        note="须有后续应交保险费。"+("期满后红利处理未明示。" if pid==16 else
                             "抵交下一期，余款不计息，交费期满后转累积生息。"))
            if pid!=16:
                item["quote"] = "交费期满后，抵交保险费方式自动变更为累积生息方式"
        if key=="accumulate":
            rule=rate_rule(pid)
            if not rule:continue
            item.update(rule)
        methods.append(item)
    source = "仅此方式" if len(methods)==1 else "投保未选择时的约定"
    if pid in (16,360,363,364):
        source = "试算初选，按投保约定办理"
    out = dict(distribution="增额红利" if pid==20 else "现金红利",
               documentId=doc,page=page,quote=quote,methods=methods,
               default=default,defaultSource=source,defaultPage=4 if pid in (17,23) else page)
    out["defaultPage"] = {360:4,363:5}.get(pid,out["defaultPage"])
    out["defaultQuote"] = {
        16:"现金红利的处理方式以您在投保单上所选的为准",
        17:"未选择红利领取方式，则以购买交清保额的方式办理",
        20:quote,23:"未选择红利领取方式，则以累积生息的方式办理",
        164:"红利将存放于本公司，按公司每年确定并公布的红利累积利率以年复利方式累积生息",
        264:"本合同的红利实现方式为购买交清增额保险",
        265:"投保时没有选定红利实现方式，本公司按购买交清增额保险方式办理",
        415:"未选择红利领取方式，则我们按累积生息方式办理",
        **{k:"未选择红利领取方式，则以累积生息方式办理" for k in (214,215,220)},
        **{k:"红利的领取方式在保险单上载明" for k in (360,363,364)},
        **{k:"未选择红利领取方式，则我们按购买交清增额保险的方式办理" for k in (411,412)},
    }[pid]
    if pid==16:
        out["note"]="储存于本公司未明确计息，不作为累积生息。抵付顺序按试算假设展示。"
    return out

# 已审阅说明书叶列。表头的“交清增额”表示现金红利的用途。
_FLOW = {
    16:("cash","c08",None), 17:("paid_up","c08",None),
    20:("addition","annual_addition_d",None), 164:("accumulate","annual_cash_d","accumulated_cash_d"),
    215:("accumulate","annual_cash_d","accumulated_cash_d"), 220:("accumulate","c13","c15"),
    264:("paid_up","c07",None),265:("paid_up","annual_addition_d",None),
    360:("cash","c05",None),363:("cash","annual_cash_d",None),
    364:("accumulate","c05","c07"),411:("paid_up","c11",None),
    412:("paid_up","annual_addition_d",None),415:("accumulate","c10","c11"),
}
_ZERO = Decimal(0)


def _source(pid, table):
    keys = {c["column_key"] for c in table["columns"]}
    if pid == 23:
        return (("accumulate","annual_cash_d","accumulated_cash_d") if "annual_cash_d" in keys else
                ("paid_up","annual_addition_d",None))
    if pid == 214:
        return (("paid_up","c10",None) if "c14" in keys else ("accumulate","c10","c12"))
    return _FLOW[pid]


def _decimal(value):
    if isinstance(value,dict):
        value = value.get("amount")
    if value is None or value=="":
        return None
    try:
        val = Decimal(str(value))
    except (ValueError,InvalidOperation):
        return None
    return val if val.is_finite() else None


def _cell(value, formula, reason=None):
    if value is None:
        return dict(status="missing_input",gap=True,reason=reason or "前序年度缺少红利或计价依据，累计值暂无法确定。",
                    evidence_refs=["dividend-method"])
    return dict(status="estimated",gap=False,
                amount=format(value.quantize(Decimal("0.01"),rounding=ROUND_HALF_UP),"f"),
                calculated_amount=format(value,"f"), formula=formula, evidence_refs=["dividend-method"])


def _plus(a,b):
    return None if a is None or b is None else a+b


def _accumulate(balance, flow, growth):
    # 首次入账前没有利息基数，首年利率未知不影响该年余额。
    if balance==0:
        return flow
    if balance is None or flow is None or growth is None:
        return None
    return balance*growth+flow


def _flows(pid, table, raw, result, source):
    kind,key,total = source
    index = {col["column_key"]:i for i,col in enumerate(table["columns"])}
    vals,balances,original = {},{},{}
    for row in table["rows"]:
        y = row["year"]
        if key in index:
            v = row["cells"][index[key]]
            if not v.get("gap") and _decimal(v) is not None:
                vals[y] = _decimal(v)
                original[y] = v
        if total in index:
            balances[y] = _decimal(row["cells"][index[total]])
    # 保留原始精度。现金和新增交清保额不可混读。
    for item in raw.get("rows",[]):
        y = item.get("policy_year") or item.get("source_year")
        facts = item.get("fixed_cash") or item.get("direct_addition") or {}
        if kind=="paid_up":
            v = _decimal(facts.get("new_addition",facts.get("annual_addition")))
        else:
            v = _decimal(facts.get("annual_cash_dividend"))
        if v is not None:
            vals[y] = v
        if total:
            b = _decimal(facts.get("accumulated_cash_value",facts.get("cumulative_cash_dividend")))
            if b is not None:
                balances[y] = b
    return vals,balances,original


def _base_indices(table):
    # 保留基础利益与保证列，清除原方法的相关红利列及其合计。
    for i,c in enumerate(table["columns"]):
        if c.get("category") not in ("axis","guaranteed"):
            continue
        text = "".join(c.get("headers",[]))+c.get("label","")
        if not any(s in text for s in ("交清增额","红利","增额红利")):
            yield i


def _columns(pid, method):
    out = [("method_annual","当年现金红利")]
    if method=="cash":
        out.append(("cash_received","累计领取现金红利"))
    elif method=="accumulate":
        out.append(("cash_balance","年末累积红利"))
    elif method=="offset":
        out.extend([("offset_used","本年初抵交金额"),("net_premium","本年实际缴费"),
                    ("offset_pending","年末待抵交余额"),
                    ("cash_balance","缴清后待处理红利" if pid==16 else "交费期满后累积红利")])
    else:
        out.extend([("paid_new","当年新增交清保额"),("paid_balance","累计交清保额"),
                    ("paid_cv","交清增额现金价值"),("paid_death","交清增额身故保险金" if pid==360 else "交清增额身故或全残保险金")])
        if pid==360:
            out.append(("paid_annuity","交清增额养老保险金（年领）"))
    return [dict(column_key=k,label=name,headers=[name],unit="CNY",scenario="illustrated",
                 category="non_guaranteed",evidence_refs=["dividend-method"]) for k,name in out]


def _paid_up(pid, data, year, pay, total, cash, prices):
    unit = _decimal(prices.get("purchase",{}).get(year))
    cv = _decimal(prices.get("cash_value",{}).get(year))
    added = (_ZERO if cash==0 else cash/unit if cash is not None and unit and unit>0 else None)
    total = _plus(total,added)
    # 已核实单位现价为零时，不依赖尚未披露的本年购买净费率。
    price = (_ZERO if total==0 or cv==0 else total*cv if total is not None and cv is not None and cv>=0 else None)
    reason = "缺少对应年度的交清增额净费率，不能由现金红利换算购买保额。" if cash is not None else "缺少本年现金红利。"
    cells = [_cell(added,"当年现金红利为零，无新增交清保额。" if cash==0 else f"当年现金红利 ÷ 每元交清保额净费率 {unit}。",reason),
             _cell(total,"上年累计交清保额加本年新增交清保额。"),
             _cell(price,"累计交清保额为零，增额现价为零。" if total==0 else f"累计交清保额 × 每元增额现价 {cv}。","缺少对应年度增额现价或已购保额。")]
    death = price
    if pid==363 and data.age+year-1>=18 and year>pay:
        death = max(price,total*Decimal("1.0175")**(year-1)) if price is not None and total is not None else None
    cells.append(_cell(death, "按增额现价给付。" if pid==360 else
                       "按年末周年切换前演示。投保年龄加保单年度减1满18岁且保单年度大于缴费年数时，取增额现价与累计交清保额乘1.0175的（保单年度减1）次方中的较大值。此前按增额现价。",
                       "需核实当年增额现价或累计交清保额。"))
    if pid==360:
        axes = getattr(data,"scenario_axes",None) or {}
        start = axes.get("annuity_start_age")
        freq = axes.get("annuity_frequency")
        benefit = None
        if start is not None and freq=="annual" and total is not None:
            elapsed = data.age+year-int(start)
            benefit = _ZERO if elapsed<0 else total*(Decimal("1.2") if elapsed>=10 else 1)
        cells.append(_cell(benefit,"按年领取，首领起前10个年度按累计交清保额，第11年起按1.2倍。假设先购买再给付。",
                           "缺少年领条件或累计交清保额。月领不能直接套用年领金额。"))
    return cells,total


def apply(pid,case,data,frozen,raw,result,factor,method,rate):
    """Transform the display only. Never mutate the scenario, frozen snapshot or source rows."""
    spec = describe(pid)
    if not method and rate is None:
        return
    if not spec:
        raise ValueError("该产品未核定此红利方式。")
    method = method or spec["default"]
    chosen = next((m for m in spec["methods"] if m["id"]==method),None)
    if not chosen:
        raise ValueError("该说明书不支持所选红利实现方式。")
    interest = _decimal(rate)
    if rate is not None:
        if method not in ("accumulate","offset"):
            raise ValueError("当前红利方式不适用累息率。")
        if interest is None or not 0<=interest<=100:
            raise ValueError("请填写 0 至 100 之间的年累息百分数。")
    pay = 1 if data.is_single else data.payment_years
    if method=="offset" and (not pay or pay<2):
        raise ValueError("抵交保险费须有后续应交保险费，趸交或仅交一期不适用。")
    if pid==16 and method=="offset" and interest is not None:
        raise ValueError("抵付保险费的缴清后处理方式未明示，不能预设自动转累积生息。")
    if not case.get("tables"):
        return
    tables = case["tables"]
    expected = "accumulate" if method=="offset" else method
    tables.sort(key=lambda t:_source(pid,t)[0]!=expected)
    table = tables[0]
    source = _source(pid,table)
    indices = {c["column_key"]:n for n,c in enumerate(table["columns"])}
    has_balance = source[0]=="accumulate" and source[2] in indices
    rule=rate_rule(pid) if method in ("accumulate","offset") else {}
    fixed=_decimal(rule.get("rate"))
    if fixed is not None:
        if interest is not None and interest!=fixed:
            raise ValueError("本产品已确定演示年累息率，不接受其他利率。")
        interest=fixed
    elif method in ("accumulate","offset") and rule and interest is None:
        interest=Decimal("1.75")
    native = method==source[0] and (rate is None or fixed is not None)
    if method=="accumulate" and not has_balance:native=False
    rate_source=rule.get("rateSource")
    if pid==16 and method=="offset":
        rate_source = "缴清后处理未明示，单列待处理金额，不计入利息"
    case["dividendMethod"] = dict(id=method,label=chosen["label"],distribution=spec["distribution"],
        rate=None if interest is None else format(interest,"f"),rateSource=rate_source,
        rateMode=rule.get("rateMode"),ratePage=rule.get("ratePage"),
        documentId=spec["documentId"],page=spec["page"],quote=spec["quote"])
    if native:
        if method=="accumulate" and case.get("curve") and interest is not None:
            # Use the published balance at observed points; interpolate cash only.
            # Apply the same baseline at every unobserved year, including extensions.
            curve = case["curve"]
            curve.pop("impliedRates",None)
            curve.update(accumulationRate=str(interest/100),accumulationRateSource=rate_source)
            flows,_,_ = _flows(pid,table,raw,result,source)
            carry = _ZERO
            previous = 0
            linked={"survival_total_d":"survival_total_g","death_total_d":"death_total_g"}
            if pid in (214,220):linked.update(c04="c03",c06="c05")
            for row in table["rows"]:
                year = row["year"]
                balance = row["cells"][indices[source[2]]]
                if balance.get("status")=="original" and not balance.get("gap"):
                    carry = _decimal(balance)
                else:
                    if year!=previous+1:carry=None
                    carry=_accumulate(carry,flows.get(year),1+interest/100)
                    if carry is not None:
                        balance.update(gap=False,amount=str(carry.quantize(Decimal(1),rounding=ROUND_HALF_UP)),
                                       status="estimated",calculated_amount=str(carry),
                                       formula=f"上年末余额 × (1 + {interest}%) + 当年红利。")
                        for dst,base in linked.items():
                            if base not in indices or dst not in indices:continue
                            original=row["cells"][indices[base]]
                            base_amount=_decimal(original)
                            if base_amount is None or original.get("gap"):continue
                            current=row["cells"][indices[dst]]
                            if current.get("status")=="original":continue
                            current.update(amount=str((base_amount+carry).quantize(Decimal(1),rounding=ROUND_HALF_UP)),
                                           calculated_amount=str(base_amount+carry),status="estimated",gap=False,
                                           formula="对应保证总利益加本年末累积红利。")
                previous=year
            table["missing"]=sum(bool(c.get("gap")) for r in table["rows"] for c in r["cells"])
        case["publication_status"]="partial" if table.get("missing") else (
            "estimated" if (case.get("curve") or {}).get("estimatedCells") else "complete")
        return
    if source[0]=="addition":
        raise ValueError("直接增额红利不能作为现金红利使用。")
    values,balances,originals = _flows(pid,table,raw,result,source)
    prices = {}
    if method=="paid_up" or source[0]=="paid_up":
        from dividend_prices import prices as lookup
        prices = lookup(pid,frozen,data) or {}
    premium = _decimal(raw.get("annual_premium")) or _decimal(result.get("annual_premium")) or _decimal(getattr(data,"annual_premium",None))
    title = chosen["label"]+" · 红利方式试算"
    keep = list(_base_indices(table))
    extra = _columns(pid,method)
    if method=="accumulate" and source[0]=="accumulate" and not has_balance and source[1] in indices:
        extra[0]=table["columns"][indices[source[1]]]
    rows = []
    notes = ["基础利益沿用本次试算。以下红利仅作情景估算，保单红利不保证。"]
    if source[0]=="paid_up":
        notes.append("以本年新增交清保额和本年单位净费率估算现金红利。原案增额可能参与分红，切换方式后的实际分配未必相同。")
    if method=="paid_up":
        notes.append("按给定现金红利购买交清保额，未另行假设增额部分未来新增分红。")
    if pid==363 and method=="paid_up":
        notes.append("说明书954第4页。交清增额身故或全残给付与基础身故采用相同的年末周年切换前演示假设。投保年龄加保单年度减1满18岁且保单年度大于缴费年数后，在增额现价与增额有效保险金额中取大。此前按增额现价。")
    if method=="offset":
        notes.append(chosen["note"])
    if pid==16:
        notes.append(spec["note"])
    if rate_source:
        notes.append(rate_source+(f" {interest}%" if interest is not None else "")+"。")
    case["evidence"] = {**case.get("evidence",{}),"dividend-method":dict(
        source_ref="brochure",page=chosen["page"],quote=chosen["quote"])}
    # Existing cash tables keep their complete header hierarchy and guarantees.
    # Only the balance and any totals which use it are replaced on an override.
    revise = method=="accumulate" and has_balance
    linked = {"survival_total_d":"survival_total_g","death_total_d":"death_total_g"}
    if pid in (214,220):
        linked.update(c04="c03",c06="c05")
    total = carry = _ZERO
    previous = 0
    for row in table["rows"]:
        y = row["year"]
        if y!=previous+1:
            total = carry = None
        previous = y
        value = values.get(y)
        flow = value
        formula = "本次试算的年度现金红利。"
        reason = "缺少本年红利披露或适用的年度参考值。"
        if source[0]=="paid_up":
            unit = _decimal(prices.get("purchase",{}).get(y))
            flow = _ZERO if value==0 else value*unit if value is not None and unit and unit>0 else None
            formula = "年度新增交清保额为零，假设当年现金红利为零。" if value==0 else f"年度新增交清保额 {value} × 每元保额本年净费率 {unit}。"
            if value is not None:
                reason = "缺少对应年度的交清增额净费率，不能把新增交清保额当作现金红利。"
        annual = _cell(flow,formula,reason)
        if source[0]!="paid_up" and y in originals and (originals[y].get("status")=="original"
                or (method=="accumulate" and source[0]=="accumulate")):
            annual = dict(originals[y])
        cells = [annual]
        if method=="paid_up":
            pay_for_event = 0 if data.is_single else pay
            tail,total = _paid_up(pid,data,y,pay_for_event,total,flow,prices)
            cells.extend(tail)
        elif method=="cash":
            total = _plus(total,flow)
            cells.append(_cell(total,"历年已领取的现金红利相加，不计息。"))
        else:
            growth = 1+interest/100 if interest is not None else None
            if method=="offset":
                due = premium if y<=pay else _ZERO
                used = (_ZERO if due==0 or carry==0 else
                        min(due,carry) if due is not None and carry is not None else None)
                net = due-used if due is not None and used is not None else None
                left = carry-used if carry is not None and used is not None else None
                if y<pay:
                    carry = _plus(left,flow)
                    total = _ZERO
                elif y==pay:
                    total = _plus(left,flow)
                    carry = _ZERO
                elif pid==16:
                    total = _plus(total,flow)
                else:
                    total = _accumulate(total,flow,growth)
                cells.extend([_cell(used,"当期应交保费与上年末待抵交余额取小，首年无抵交。"),
                              _cell(net,"当期应交保费减本年初实际抵交金额。"),
                              _cell(carry,"年初抵交后的剩余款加当年红利，期满转出。")])
            else:
                total = _accumulate(total,flow,growth)
            explanation = ("缴清后未确定处理方式，单列红利之和，不假定利息。" if method=="offset" and pid==16 else
                           "上年末余额先计息，再加当年红利。"+(f"本年增长因子 {growth:.8f}。" if growth else ""))
            gap = "累息率未披露，请输入年累息率假设。" if growth is None and flow is not None else None
            cells.append(_cell(total,explanation,gap))
        if revise:
            revised_cells=list(row["cells"])
            revised_cells[indices[source[2]]]=cells[-1]
            for target,base in linked.items():
                if target not in indices or base not in indices:continue
                guaranteed=row["cells"][indices[base]]
                basis=None if guaranteed.get("gap") else _decimal(guaranteed)
                revised_cells[indices[target]]=_cell(_plus(basis,total),"对应保证总利益加本年末累积红利。")
            rows.append(dict(row,cells=revised_cells))
        else:
            rows.append(dict(year=y,cells=[row["cells"][i] for i in keep]+cells))
    missing = sum(bool(c.get("gap")) for r in rows for c in r["cells"])
    columns = table["columns"] if revise else [table["columns"][i] for i in keep]+extra
    if method=="accumulate" and not revise:
        # Keep the flow and balance together next to premiums, even on wide tables.
        first = next((k for k,c in enumerate(columns[:-2])
                      if c.get("category")!="axis" and "保险费" not in c.get("label","")
                      and "保费" not in c.get("label","")),len(keep))
        def insert_pair(values):
            return values[:first]+values[-2:]+values[first:-2] if first else values
        columns=insert_pair(columns)
        for row in rows:row["cells"]=insert_pair(row["cells"])
    revised = dict(table,title=title,columns=columns,rows=rows,
                   missing=missing,footnotes=[],conditions_match=False,
                   footnote_text=[*(table.get("footnote_text") or []),
                       *(dict(text=t,kind="method_assumption") for t in notes)])
    case["tables"] = [revised]
    case["scenario_reason"] = None
    case["publication_status"] = case["non_guaranteed_status"] = "partial" if missing else "estimated"
    if case.get("curve"):
        if rate is not None:case["curve"].pop("impliedRates",None)
        case["curve"].update(estimatedCells=sum(c.get("status")=="estimated" for r in rows for c in r["cells"]),
                             accumulationRate=str(interest/100) if interest is not None else None,
                             accumulationRateSource=rate_source)

