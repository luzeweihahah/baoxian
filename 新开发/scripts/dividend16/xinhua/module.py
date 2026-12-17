"""基于 2026-12-12 验收批次计算新华与国华分红险。"""

import csv
import gzip
import json
from collections import defaultdict
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path


ZERO = Decimal(0)
DEMO_INTEREST = Decimal("0.02")
ANNUAL_AMOUNT_GROWTH = Decimal("1.02")
SEX = {"男": "male", "女": "female"}
MISSING_MARKS = {"", "-", "—", "--", "/", "#"}


@dataclass(frozen=True)
class Product:
    unit: int
    method_page: int
    interest_page: int
    scheme: str
    traffic: bool = False


PRODUCTS = {
    "519": Product(1000, 3, 4, "xinhua_endowment", True),
    "520": Product(1000, 3, 4, "xinhua_endowment", True),
    "521": Product(1000, 3, 5, "xinhua_whole_life", True),
    "526": Product(1000, 3, 4, "xinhua_endowment"),
    "552": Product(100, 4, 6, "guohua_endowment"),
    "554": Product(100, 5, 7, "guohua_whole_life"),
}


@dataclass(frozen=True, order=True)
class Condition:
    sex: str
    age: int
    pay: int
    term: str

    def serialize(self):
        return {"sex": self.sex, "age": self.age, "pay": self.pay, "term": self.term}


@dataclass(frozen=True)
class Cell:
    value: Decimal | None
    raw: str
    page: int
    position: str

    def source(self, kind, formula):
        table, row, column = map(int, self.position.split(":"))
        return dict(kind=kind, page=self.page, table=table, row=row, column=column,
                    raw=self.raw, formula=formula)


def _number(raw):
    return None if raw.strip() in MISSING_MARKS else Decimal(raw)


def _tsv(file):
    with gzip.open(file, "rt", encoding="utf-8", newline="") as source:
        yield from csv.reader(source, delimiter="\t")


@lru_cache(maxsize=6)
def _materials(pid, root):
    candidate = root / "candidates" / pid
    rates = {}
    for role, sex, age, pay, term, _, raw, page, _, _, position in _tsv(
        root / "rate-revision" / pid / "rate.rows.tsv.gz"
    ):
        value = _number(raw)
        if role == "basic" and value is not None and value > 0:
            rates[Condition(SEX[sex], int(age), int(pay), term)] = Cell(value, raw, int(page), position)
    cash = defaultdict(dict)
    for role, term, pay, age, sex, year, raw, page, position in _tsv(candidate / "cash.rows.tsv.gz"):
        condition = Condition(SEX[sex], int(age), int(pay), term)
        if role == "main" and condition in rates:
            cash[condition][int(year)] = Cell(_number(raw), raw, int(page), position)
    brochures = json.loads((candidate / "brochure.semantics.json").read_text(encoding="utf-8"))
    return rates, cash, brochures


def _example(table, product):
    conditions = table["conditions"]
    term = conditions.get("term")
    if term is None and product.scheme.endswith("whole_life"):
        term = "终身"
    if term is None:
        raise ValueError("说明书参考案例缺保险期间")
    term = term.removesuffix("年")
    condition = Condition(SEX[conditions["sex"]], int(conditions["age"]),
                          int(conditions.get("pay_years", 1)), term.removeprefix("被保险人"))
    return dict(condition.serialize(), premium=int(conditions["stated_premium_yuan"]),
                method="accumulate", factor=100, interest=None)


def _methods(product):
    cash = {"id": "cash", "label": "现金领取", "page": product.method_page, "quote": "现金领取"}
    accumulated = "按我们公布的红利累积利率累积生息"
    if product.unit == 100:
        accumulated = "按我们每半年确定的红利累积利率以日复利方式储存生息"
    methods = [cash, {"id": "accumulate", "label": "累积生息", "page": product.method_page,
                      "quote": accumulated}]
    if product.scheme == "guohua_whole_life":
        methods.append({"id": "offset", "label": "抵交保险费", "page": product.method_page,
                        "quote": "交费期满后，抵交保险费方式自动变更为累积生息方式。",
                        "condition": "仅限期交。交费期内红利余额不计息。"})
    return methods


def _product(pid):
    try:
        return PRODUCTS[pid]
    except KeyError as exc:
        raise ValueError(f"未接入的产品号 {pid}") from exc


def spec(pid, material_root):
    product = _product(pid)
    rates, _, brochures = _materials(pid, Path(material_root).resolve())
    notes = ["红利分配为现金红利。合同默认累积生息。说明书演示年利率为2%，实际利率以保司公布为准。"]
    if product.scheme == "guohua_whole_life":
        notes.append("抵交保险费仅适用于期交。交费期内红利余额不计息，交费期满后转入累积生息。")
    if product.scheme.endswith("whole_life"):
        notes.append("现金价值表及说明书示例支持演示至期末达到105周岁，保险期间为终身。")
    return {"examples": [_example(table, product) for table in brochures],
            "axes": [condition.serialize() for condition in sorted(rates)],
            "distribution": "现金红利", "methods": _methods(product),
            "default": "accumulate", "notes": notes}


def _input_decimal(raw, label):
    try:
        value = Decimal(str(raw))
    except InvalidOperation as exc:
        raise ValueError(f"{label}须为数值") from exc
    if not value.is_finite():
        raise ValueError(f"{label}须为有限数值")
    return value


def _input_int(raw, label):
    value = _input_decimal(raw, label)
    if value != value.to_integral_value():
        raise ValueError(f"{label}须为整数")
    return int(value)


def _condition(request):
    return Condition(request.get("sex"), _input_int(request.get("age"), "投保年龄"),
                     _input_int(request.get("pay"), "交费年数"), request.get("term"))


def _validate(product, rates, brochures, request):
    condition = _condition(request)
    if condition.sex not in SEX.values() or not isinstance(condition.term, str) or condition not in rates:
        raise ValueError("投保年龄、性别、交费年数及保险期间的组合在费率表中无有效基本保险金额")
    premium = _input_decimal(request.get("premium"), "保险费")
    if premium <= 0:
        raise ValueError("保险费须大于0")
    factor = _input_decimal(request.get("factor", 100), "红利假设")
    if factor < 0 or factor > 200:
        raise ValueError("红利假设须介于0%至200%")
    method = request.get("method", "accumulate")
    if not isinstance(method, str) or method not in {item["id"] for item in _methods(product)}:
        raise ValueError("说明书未约定该红利领取方式")
    if method == "offset" and condition.pay == 1:
        raise ValueError("趸交没有后续应交保费，无法选择抵交保险费")
    interest = None
    if request.get("interest") is not None:
        if method == "cash":
            raise ValueError("现金领取不适用累积利率")
        interest = _input_decimal(request["interest"], "红利累积利率")
        if interest < 0 or interest > 1:
            raise ValueError("红利累积利率须介于0%至100%")
    index = _input_int(request.get("example", 0), "参考案例序号")
    if index < 0 or index >= len(brochures):
        raise ValueError("未找到指定的说明书参考案例")
    return condition, premium, factor, method, interest, brochures[index]


def _column_ids(table):
    columns = table["cols"]
    if columns[-1] == "累积红利/红利利益":
        return list(range(len(columns) - 4)), len(columns) - 3, len(columns) - 1
    return list(range(len(columns) - 4)), len(columns) - 2, len(columns) - 1


def _reference(table, flow_column, balance_column, years):
    flows, balances, positions = {}, {}, {}
    for row_number, row in enumerate(table["rows"], 1):
        year = int(row[0])
        flows[year] = _number(row[flow_column])
        balances[year] = _number(row[balance_column])
        positions[year] = row_number, row
    anchors = sorted(year for year, flow in flows.items() if flow is not None)
    curve = dict(flows)
    growth = 1 + DEMO_INTEREST
    for left, right in zip(anchors, anchors[1:]):
        if right - left <= 1:
            continue
        for year in range(left + 1, right):
            weight = Decimal(year - left) / (right - left)
            if flows[left] and flows[right]:
                curve[year] = flows[left] * (flows[right] / flows[left]) ** weight
            else:
                curve[year] = flows[left] + (flows[right] - flows[left]) * weight
        if balances[left] is not None and balances[right] is not None:
            implied = balances[right] - balances[left] * growth ** (right - left) - flows[right]
            total = sum(curve[year] * growth ** (right - year) for year in range(left + 1, right))
            if total > 0 and implied >= 0:
                for year in range(left + 1, right):
                    curve[year] *= implied / total
    if anchors:
        for year in range(anchors[-1] + 1, years + 1):
            curve.setdefault(year, flows[anchors[-1]])
    return curve, balances, positions


def _round(value):
    return None if value is None else int(value.to_integral_value(rounding=ROUND_HALF_UP))


def _factor(age, middle, upper):
    if age < 18:
        return Decimal(1)
    if age < middle:
        return Decimal("1.6")
    if age < upper:
        return Decimal("1.4")
    return Decimal("1.2")


def _guaranteed(product, condition, premium, basic, year, years, cash):
    paid = premium * min(year, condition.pay)
    values = [year, premium if year <= condition.pay else ZERO, paid]
    guohua = product.unit == 100
    age = condition.age + year if guohua else condition.age + year - 1
    insured = paid * _factor(age, 42 if guohua else 41, 62 if guohua else 61)
    if product.scheme == "guohua_endowment" and year == years:
        death = ZERO
    elif product.scheme == "xinhua_whole_life" and age >= 18 and year <= condition.pay:
        death = insured
    elif cash is None:
        death = None
    else:
        death = max(insured, cash)
        if age >= 18 and (product.scheme == "guohua_whole_life" and year >= condition.pay
                          or product.scheme == "xinhua_whole_life" and year > condition.pay):
            death = max(death, basic * ANNUAL_AMOUNT_GROWTH ** (year - 1))
    if product.scheme.endswith("endowment"):
        values.append(basic if year == years else ZERO)
    if product.scheme == "guohua_whole_life":
        return values + [cash, death]
    values.append(death)
    if product.traffic:
        if product.scheme == "xinhua_whole_life":
            values.append(max(paid, basic) if 18 <= age < 75 else ZERO)
        else:
            values.append(paid)
    return values + [cash]


def _evidence(kind, page, quote, formula):
    return dict(kind=kind, page=page, quote=quote, formula=formula)


def _guarantee_evidence(product, case_page, headers, rate, year_end):
    guohua = product.unit == 100
    terms = {"xinhua_endowment": 1, "xinhua_whole_life": 1,
             "guohua_endowment": 3, "guohua_whole_life": 4}[product.scheme]
    base_amount_formula = f"每期保险费 × 所选年龄、性别、交费期、保险期间的每{product.unit}元保费基本保险金额 ÷ {product.unit}"
    coefficient = ("年度末周岁未满18/18至41/42至61/62及以上分别为1.0/1.6/1.4/1.2"
                   if guohua else "按年度内18、41、61周岁保单周年日三个边界分为1.0/1.6/1.4/1.2")
    death_formula = "累计已交保费 × 给付比例与现金价值取大。"
    if product.scheme == "guohua_endowment":
        death_formula += "说明书按满期金给付后显示，满期年度该列为0。"
    if product.scheme == "xinhua_whole_life":
        death_formula = ("18周岁保单周年日前，累计实交保费和现金价值取大。成年后，在交费期间届满后首个"
                         "保单周年日前按累计实交保费 × 给付系数；之后与现金价值、"
                         "基本保险金额 × 1.02^(年度−1)三者取大。")
    if product.scheme == "guohua_whole_life":
        death_formula += "成年且最后一个交费约定日后，纳入基本保险金额 × 1.02^(年度−1)取最大值。"
    result = {}
    for index, path in enumerate(headers[:year_end]):
        label = path[-1]
        if index == 0:
            entry = _evidence("brochure", case_page, label, "由保险期间及该条件下的现金价值表年域逐年排列")
        elif index in {1, 2}:
            formula = "应交年度使用输入的每期保险费，期满后为0" if index == 1 else "每期保险费 × min(年度, 交费年数)"
            entry = _evidence("brochure", case_page, label, formula)
        elif "满期" in label:
            quote = "按本合同基本保险金额给付满期保险金" if guohua else "按基本保险金额给付满期生存保险金"
            entry = _evidence("terms", terms, quote,
                              "期满按基本保险金额给付，其余年度为0。基本保险金额=" + base_amount_formula)
        elif "特定公共交通" in label:
            if product.scheme == "xinhua_whole_life":
                entry = _evidence("terms", 2, "其金额为本合同实际交纳的保险费与基本保险金额二者之较大者",
                                  "18至75周岁保单周年日之间（含18、不含75），累计已交保费与基本保险金额取大")
            else:
                entry = _evidence("terms", 1, "其金额为本合同实际交纳的保险费", "满足条款事故条件，按累计实交保费额外给付")
        elif "现金价值" in label:
            quote = "每百元年交保险费" if guohua else "一次交清或年交保险费：1000元"
            if product.traffic and product.scheme == "xinhua_endowment":
                quote = "一次交清保险费：1000元"
            entry = _evidence("cash", 1, quote, "每期保险费 × 当年所选条件的表列年末现金价值 ÷ 列示保费基数")
        else:
            quote = "身故保险金"
            if product.scheme == "xinhua_whole_life":
                quote = "身故或身体全残保险金"
            if product.scheme == "guohua_whole_life":
                quote = "被保险人身故或全残时本合同的现金价值"
            entry = _evidence("terms", terms, quote, death_formula + coefficient + "。")
        result[str(index)] = entry
    return result, rate.source("rate", base_amount_formula)


def _headers(table, method, guaranteed, flow_column, balance_column):
    headers = [column.split("/") for column in table["cols"]]
    if method == "cash":
        if headers[balance_column][0] == "累积红利":
            headers[balance_column][0] = headers[balance_column - 1][0] = "累计领取红利（不计息）"
        else:
            headers[balance_column][-1] = headers[balance_column - 2][-1] = "累计领取红利（不计息）"
    if method == "offset":
        headers = headers[:len(guaranteed)] + [headers[flow_column - 1], headers[flow_column],
                   ["红利抵交", "当期抵交保险费"], ["红利抵交", "当年实付保险费"],
                   ["红利抵交", "年末留存待抵交红利"], ["期满转累积生息", "年末累积余额"]]
    return headers


def _red_evidence(product, table, method, base_count, flow_column, balance_column):
    flow_formula = ("披露年度使用说明书年度现金红利。间隔年按等比曲线估算并以披露余额差约束区间，"
                    "跨条件按当年目标与参考的累计名义保费之比调整，乘红利假设。")
    flow = _evidence("brochure", table["page"], table["cols"][flow_column], flow_formula)
    if method == "offset":
        offset = (_evidence("brochure", product.method_page, "红利用于抵交下一期的应付保险费",
                            "取上年末待抵交余额与当期应交保费较小值，首期及期满后为0"),
                  _evidence("brochure", product.method_page, "抵交保险费", "当期应交保险费减当期抵交金额"),
                  _evidence("brochure", product.method_page, "该余额不计利息",
                            "交费期内上年未用余额减当年抵交后加当年红利，期满转出"),
                  _evidence("brochure", product.method_page, "交费期满后，抵交保险费方式自动变更为累积生息方式",
                            "最后一期交费年度末接收结余，随后按上年末余额乘以(1+年利率)加当年红利"))
        return {str(base_count): _evidence("brochure", table["page"], "保证利益", "红利保证金额为0"),
                str(base_count + 1): flow,
                **{str(base_count + 2 + index): value for index, value in enumerate(offset)}}, list(range(base_count + 1, base_count + 6))
    if method == "accumulate":
        quote = "红利累积利率为年利率2.0%" if product.unit == 100 else "红利累积利率假设为年利率2%"
        balance = _evidence("brochure", product.interest_page, quote,
                            "同条件原假设披露余额独立引用；其余按上年末余额 × (1+年利率) + 当年红利")
    else:
        balance = _evidence("brochure", product.method_page, "现金领取", "逐年累计现金领取，不计息")
    result = {str(index): _evidence("brochure", table["page"], "保证利益", "红利保证金额为0")
              for index in range(base_count, len(table["cols"]))}
    result[str(flow_column)], result[str(balance_column)] = flow, balance
    return result, [flow_column, balance_column]


def _offset_year(year, pay, due, dividend, unpaid, balance, interest):
    deduction = ZERO if year == 1 or year > pay else None if unpaid is None else min(due, unpaid)
    actual = None if deduction is None else due - deduction
    if year <= pay:
        unpaid = None if unpaid is None or deduction is None or dividend is None else unpaid - deduction + dividend
        if year == pay:
            balance, unpaid = unpaid, ZERO
    else:
        balance = None if balance is None or dividend is None else balance * (1 + interest) + dividend
    return deduction, actual, unpaid, balance


def compute(pid, material_root, request):
    product = _product(pid)
    rates, cash_rows, brochures = _materials(pid, Path(material_root).resolve())
    condition, premium, factor, method, custom_interest, table = _validate(product, rates, brochures, request)
    rate = rates[condition]
    basic = premium * rate.value / product.unit
    years = 105 - condition.age if condition.term == "终身" else int(condition.term)
    interest = DEMO_INTEREST if custom_interest is None else custom_interest
    reference = _example(table, product)
    guaranteed, flow_column, balance_column = _column_ids(table)
    base_count = len(guaranteed)
    headers = _headers(table, method, guaranteed, flow_column, balance_column)
    curve, anchor_balances, positions = _reference(table, flow_column, balance_column, years)
    anchored = (method == "accumulate" and interest == DEMO_INTEREST
                and condition == _condition(reference))
    evidence, basic_source = _guarantee_evidence(product, table["page"], headers, rate, base_count)
    red_evidence, nonguaranteed = _red_evidence(product, table, method, base_count, flow_column, balance_column)
    evidence.update(red_evidence)

    rows, gaps, sources = [], {}, {}
    balance = unpaid = ZERO
    for year in range(1, years + 1):
        cell = cash_rows[condition].get(year)
        cash = None if cell is None or cell.value is None else premium * cell.value / product.unit
        values = _guaranteed(product, condition, premium, basic, year, years, cash)
        ratio = premium * min(year, condition.pay) / (reference["premium"] * min(year, reference["pay"])) * factor / 100
        flow = curve.get(year)
        dividend = ZERO if factor == 0 else None if flow is None else flow * ratio
        if method == "offset":
            deducted, actual, unpaid, balance = _offset_year(year, condition.pay, values[1], dividend, unpaid, balance, interest)
            values += [ZERO, dividend, deducted, actual, unpaid, balance]
        else:
            if anchored and anchor_balances.get(year) is not None:
                balance = anchor_balances[year] * ratio
            elif balance is None or dividend is None:
                balance = None
            else:
                balance = balance * (1 + interest if method == "accumulate" else 1) + dividend
            values += [ZERO] * (len(headers) - base_count)
            values[flow_column], values[balance_column] = dividend, balance
        rows.append([year] + [_round(value) for value in values[1:]])

        for column, value in enumerate(values):
            key = f"{year}:{column}"
            label = headers[column][-1]
            if value is None:
                gaps[key] = (f"同版现金价值表无所选性别、投保年龄、交费期、保险期间的第{year}年可用年末现金价值"
                             if column < base_count else f"第{year}年缺可用于计算{label}的说明书年度现金红利或之前年度的余额")
            if "现金价值" in label and cell is not None:
                sources[key] = cell.source("cash", evidence[str(column)]["formula"])
            if "满期" in label and year == years:
                sources[key] = basic_source
            if product.scheme == "guohua_endowment" and year == years and label == "身故保险金":
                sources[key] = _evidence("brochure", table["page"], "数据显示为给付满期保险金后的保险利益",
                                         "本列满期年度按已给付满期保险金的时点显示为0")
        if year in positions:
            row_number, source_row = positions[year]
            target = base_count + 1 if method == "offset" else flow_column
            sources[f"{year}:{target}"] = dict(kind="brochure", page=table["page"], row=row_number,
                                                 column=flow_column, raw=source_row[flow_column],
                                                 formula="参考现金红利 × 目标与参考的当年累计保费之比 × 红利假设")
            if anchored and anchor_balances.get(year) is not None:
                sources[f"{year}:{balance_column}"] = dict(kind="brochure", page=table["page"], row=row_number,
                    column=balance_column, raw=source_row[balance_column],
                    formula="披露余额 × 保费比例 × 红利假设；同条件及原保费100%直接引用")

    wait = 90 if product.scheme == "guohua_endowment" else 180
    notes = [f"利益均按元显示。年度末保障演示按{wait}日等待期后的给付口径，须满足保险责任条件。",
             "红利为非保证利益。插值用披露年度红利与累积余额，末个披露年度后沿用末年参考流量；目标条件变化时按当年累计保费比例缩放。"]
    if product.unit == 100:
        notes.append("国华的身故或全残给付年龄按保单年度末周岁演示。")
    if condition.term == "终身":
        notes.append("演示覆盖现价表可验证的年域，至期末达到105周岁。保险期间为终身。")
    if method in {"accumulate", "offset"}:
        basis = "说明书演示" if custom_interest is None else "用户输入"
        notes.append(f"按{basis}年利率{interest * 100:g}%演示累积生息。实际红利累积利率以保司公布为准。")
        if product.unit == 100:
            notes.append("国华按每半年公布的利率逐日复利。年度演示将输入年利率作为有效年利率用于年度余额结转。")
    if method == "offset":
        notes.append("交费期内留存红利不计息，最后一期交费年度末留存红利转入累积生息。保费列列示合同应交金额。")
    return dict(headers=headers, rows=rows, nonguaranteed=nonguaranteed, gaps=gaps, notes=notes,
                evidence=evidence, sources=sources, basic_amount=_round(basic), basic_amount_source=basic_source)
