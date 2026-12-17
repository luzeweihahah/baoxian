"""Lookup per-unit conversion prices in the selected edition, never in a brochure curve."""
from decimal import Decimal

def prices(pid, frozen, data):
    if pid == 360:
        from tk360_prices import prices as tk_prices
        return tk_prices(data)
    from baoxian_api.fixed_cash_dividend import _cells, _value
    profile = next((p for p in frozen.get("fixed_cash_profiles") or []
                    if p.get("purchase") and p.get("product_id")==pid
                    and p.get("edition")==frozen.get("edition")), {})
    result = {}
    for name, collection, segment in (("purchase","rates","net_premium"),
                                      ("cash_value","cash_values","paid_up_addition")):
        role = profile.get(name)
        if pid == 411:
            # The direct illustration has no purchase profile. Both matrices include the net segment.
            matches = [(a,s) for a in frozen.get(collection,[]) if a['source'].get('product_id')==pid
                       for s in a['result']['segments'] if s['id']==segment]
            if len(matches)!=1:
                continue
            art,entry = matches[0]
            if name=="purchase" and entry["conditions"].get("rate_role")!="paid_up_purchase_net":
                continue
            role = dict(collection=collection,source=art["source"],segment=segment,
                        measure=entry["measure"],conditions=entry["conditions"])
        if not role:
            continue
        measure = role["measure"]
        quantity = ("single_premium" if pid==411 else "paid_up_net_premium") if name=="purchase" else "cash_value"
        denominator = "sum_assured" if pid==411 else "paid_up_addition"
        if (measure.get("quantity")!=quantity or measure.get("denominator")!=denominator
                or measure.get("unit")!="CNY" or not measure.get("basis")):
            continue
        if data.is_single and role['conditions'].get('payment_mode')=='annual':
            role = dict(role, conditions=dict(role['conditions'], payment_mode='single'))
            single_segments = {(363,"addition-annual"):"addition-single",
                               (23,"net-annual"):"net-single",
                               (23,"addition-cash-annual"):"addition-cash-single"}
            role["segment"]=single_segments.get((pid,role["segment"]),role["segment"])
            if role.get('coordinate_keys'):
                role['coordinate_keys']=list(dict.fromkeys([*role['coordinate_keys'],'payment_mode']))
        cells, _ = _cells(frozen,pid,data,role)
        basis = Decimal(str(role['measure']['basis']))
        if not basis.is_finite() or basis<=0:
            continue
        result[name] = {y: value/basis for y in cells if
                        (value:=_value(cells,y,name)[0]) is not None}
    return result

