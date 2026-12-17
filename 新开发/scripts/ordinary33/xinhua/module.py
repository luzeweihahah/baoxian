"""新华、信泰、和谐、国华和农银的非分红产品逐年演示。"""

import csv
import gzip
import json
from collections import defaultdict
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path


ZERO = Decimal(0)
GROWTH = Decimal("1.025")
SEXES = {"男": "male", "女": "female"}
MISSING = {"", "-", "—", "--", "/", "#"}


@dataclass(frozen=True)
class Product:
    rule: str
    rate_unit: int = 1000
    cash_basis: str = "premium"
    last_age: int = 105
    traffic: str | None = None


PRODUCTS = {
    "515": Product("xinhua_life", traffic="rail_air"),
    "516": Product("xinhua_life", traffic="maximum"),
    "517": Product("xinhua_endowment"),
    "518": Product("xinhua_life", traffic="basic"),
    "531": Product("xintai_life"),
    "546": Product("care_with_allowance", last_age=106),
    "547": Product("care", last_age=106),
    "550": Product("guohua_life", rate_unit=100),
    "551": Product("guohua_life", rate_unit=100),
    "553": Product("guohua_endowment", rate_unit=100),
    "556": Product("nongyin_life", cash_basis="basic_amount"),
}


@dataclass(frozen=True, order=True)
class Condition:
    sex: str
    age: int
    pay: int
    term: str

    def serialize(self):
        return dict(sex=self.sex, age=self.age, pay=self.pay, term=self.term)


@dataclass(frozen=True)
class Cell:
    raw: str
    page: int
    coordinate: str

    @property
    def amount(self):
        return None if self.raw in MISSING else Decimal(self.raw)

    def source(self, kind, formula):
        table, row, column = map(int, self.coordinate.split(":"))
        return dict(kind=kind, page=self.page, table=table, row=row, column=column,
                    raw=self.raw, formula=formula)


def _product(pid):
    try:
        return PRODUCTS[pid]
    except KeyError as exc:
        raise ValueError(f"未接入产品 {pid}") from exc


def _tsv(path):
    with gzip.open(path, "rt", encoding="utf-8", newline="") as data:
        yield from csv.reader(data, delimiter="\t")


@lru_cache(maxsize=len(PRODUCTS))
def _data(pid, root):
    candidate = root / "candidates" / pid
    rates = {}
    for role, sex, age, pay, term, _, raw, page, _, _, coordinate in _tsv(
        root / "rate-revision" / pid / "rate.rows.tsv.gz"
    ):
        if role != "basic":
            continue
        cell = Cell(raw, int(page), coordinate)
        amount = cell.amount
        if amount is not None and amount > 0:
            rates[Condition(SEXES[sex], int(age), int(pay), term)] = cell
    cash = defaultdict(dict)
    for role, term, pay, age, sex, year, raw, page, coordinate in _tsv(candidate / "cash.rows.tsv.gz"):
        condition = Condition(SEXES[sex], int(age), int(pay), term)
        if role == "main" and condition in rates:
            cash[condition][int(year)] = Cell(raw, int(page), coordinate)
    brochures = json.loads((candidate / "brochure.semantics.json").read_text(encoding="utf-8"))
    return rates, cash, brochures


def _example(table, terms):
    conditions = table["conditions"]
    term = conditions.get("term")
    if term is None and len(terms) == 1:
        term = next(iter(terms))
    if term is None:
        raise ValueError("说明书试算条件缺保障期间")
    condition = Condition(SEXES[conditions["sex"]], int(conditions["age"]),
                          int(conditions.get("pay_years", 1)), term.removeprefix("被保险人").removesuffix("年"))
    return dict(condition.serialize(), premium=int(conditions["stated_premium_yuan"]))


def _terms(rates):
    terms = sorted({condition.term for condition in rates})
    return {term: {"kind": "fixed", "years": int(term)} if term.isdecimal() else {"kind": "whole_life"}
            for term in terms}


def _notes(product, term=None):
    notes = []
    if term == "终身" or term is None and product.rule.endswith(("life", "care", "allowance")):
        notes.append(f"保险期间为终身，逐年演示覆盖至期末达到{product.last_age}周岁，对应同版现金价值表的披露年域。")
    if product.rule.startswith("care"):
        notes.extend(["按同一保单年度内进入长期护理状态且持续至观察期结束演示，使用保单年度末的保费和现金价值。",
                      "观察期通常连续90天。观察期结束未满6周岁时须持续至年满6周岁才可给付，本次以年末年龄演示。",
                      "疾病身故给付按180日等待期后演示，护理和疾病身故各自按其给付条件计算。"])
    if product.rule.startswith("xinhua"):
        notes.append("保障利益为正常年度末演示，采用180日等待期后适用的给付方式。")
    if product.rule == "xinhua_endowment":
        notes.append("满期生存和身故为不同给付情形，满期年度按说明书分别展示相应利益。")
    if product.traffic == "rail_air":
        notes.append("客运列车及航空意外附加给付按单一合同、无其他累计给付演示，同一被保险人累计以2000万元为限。")
    if product.rule.startswith("guohua"):
        notes.append("正常给付按180日等待期后演示。由原始投保年龄加保单年度得到期末周岁，按条款年龄分段演示比例。")
    if product.rule == "guohua_endowment":
        notes.append("身故和满期保险金择一给付，说明书按满期给付后显示该年度身故给付及退保金。")
    if product.rule == "nongyin_life":
        notes.append("现金价值按每1000元基本保险金额换算。本次使用标准费率，健康加费根据保险人另行核定。")
    return notes


def spec(pid, material_root):
    product = _product(pid)
    rates, _, brochures = _data(pid, Path(material_root).resolve())
    terms = _terms(rates)
    examples = []
    for table in brochures:
        example = _example(table, terms)
        if example not in examples:
            examples.append(example)
    return dict(axes=[condition.serialize() for condition in sorted(rates)], examples=examples,
                terms=terms, notes=_notes(product))


def _decimal(value, label):
    try:
        number = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"{label}须为数字") from exc
    if not number.is_finite():
        raise ValueError(f"{label}须为有限值")
    return number


def _integer(value, label):
    number = _decimal(value, label)
    if number != number.to_integral_value():
        raise ValueError(f"{label}须为整数")
    return int(number)


def _condition(request):
    sex, term = request.get("sex"), request.get("term")
    if sex not in SEXES.values() or not isinstance(term, str):
        raise ValueError("请选择有效性别及保险期间")
    return Condition(sex, _integer(request.get("age"), "投保年龄"), _integer(request.get("pay"), "交费年数"), term)


def _factor(age, middle=41, upper=61):
    if age < 18:
        return Decimal(1)
    if age < middle:
        return Decimal("1.6")
    if age < upper:
        return Decimal("1.4")
    return Decimal("1.2")


def _larger(cash, *candidates):
    return None if cash is None else max(cash, *candidates)


def _benefits(product, condition, year, years, premium, basic, cash):
    due = premium if year <= condition.pay else ZERO
    paid = premium * min(year, condition.pay)
    year_end_age = condition.age + year
    attained_age = year_end_age - 1
    insured = paid * _factor(attained_age)
    effective = basic * GROWTH ** (year - 1)
    rule = product.rule
    if rule == "xinhua_endowment":
        return [year, due, paid, basic if year == years else ZERO, _larger(cash, insured), cash]
    if rule == "guohua_endowment":
        death = ZERO if year == years else _larger(cash, paid * _factor(year_end_age, 42, 62))
        return [year, due, paid, cash, death, basic if year == years else ZERO]
    if rule == "xinhua_life":
        if attained_age < 18:
            death = _larger(cash, paid)
        elif year <= condition.pay:
            death = insured
        else:
            death = _larger(cash, insured, effective)
        traffic = ZERO
        if 18 <= attained_age < 75:
            if product.traffic == "rail_air":
                traffic = min(Decimal(20000000), basic * Decimal("1.5"))
            elif product.traffic == "maximum":
                traffic = max(paid, basic)
            else:
                traffic = basic
        return [year, due, paid, death, traffic, cash]
    if rule.startswith("care"):
        if year_end_age < 6:
            care = "-"
        elif attained_age >= 18 and year > condition.pay:
            care = _larger(cash, insured, effective)
        else:
            care = _larger(cash, insured)
        values = [year, year_end_age, due if due > 0 else "-", paid, care, _larger(cash, paid)]
        if rule == "care_with_allowance":
            values.append(basic * Decimal("0.025") if 6 <= year_end_age and attained_age < 80 else "-")
        return values + [cash]
    if rule == "guohua_life":
        insured = paid * _factor(year_end_age, 42, 62)
        death = _larger(cash, insured, effective) if year_end_age >= 18 and year >= condition.pay else _larger(cash, insured)
        return [year, due, paid, cash, death]
    if rule == "xintai_life":
        death = _larger(cash, insured, effective) if attained_age >= 18 and year >= condition.pay else _larger(cash, insured)
        return [year, year_end_age, due, paid, death, cash]
    death = _larger(cash, insured, effective) if attained_age >= 18 and year > condition.pay else _larger(cash, insured)
    return [year, attained_age, due, paid, basic, effective, death, cash]


def _evidence(kind, page, quote, formula):
    return dict(kind=kind, page=page, quote=quote, formula=formula)


def _column_evidence(product, labels, case_page):
    rule = product.rule
    growth_text = "基本保险金额 × 1.025^(保单年度−1)"
    ages = "计算给付用原始投保年龄+年度−1，未满18、18至40、41至60、61及以上对应100%、160%、140%、120%。"
    if rule.startswith("guohua"):
        ages = "期末周岁未满18、18至41、42至61、62及以上对应100%、160%、140%、120%。"
    if rule == "xinhua_life":
        death = _evidence("terms", 1, "身故或身体全残保险金金额为以下三者之最大者",
                          f"成年前取累计实交保费与期末现金价值较大值；成年后在交费期满后首个保单周年日前取累计实交保费乘比例，之后与现金价值、{growth_text}三者取大。{ages}")
        traffic_formula = {"rail_air": "取基本保险金额的1.5倍与2000万元较小值",
                           "maximum": "取累计实交保费与基本保险金额较大值", "basic": "取基本保险金额"}
        traffic_quote = {"rail_air": "基本保险金额的1.5 倍", "maximum": "基本保险金额二者之较大者",
                         "basic": "其金额为基本保险金额"}
        transportation = _evidence("terms", 2, traffic_quote[product.traffic],
                                   f"符合条款所列交通事故条件及18至未满75周岁保单周年日时，{traffic_formula[product.traffic]}。")
    elif rule.endswith("endowment"):
        formula = f"取累计实交保费乘比例和期末现金价值较大值。{ages}"
        if rule == "guohua_endowment":
            formula += "按说明书，满期年度按已给付满期金时点显示本列为0。"
        death = _evidence("terms", 3 if rule == "guohua_endowment" else 1, "身故保险金", formula)
    elif rule.startswith("care"):
        death = _evidence("terms", 5 if rule == "care_with_allowance" else 4,
                          "两项金额的较大者给付疾病身故保险金", "经过等待期，取累计交纳保费和现金价值较大值")
    else:
        page = 4 if rule == "guohua_life" else 3
        quote = {"guohua_life": "被保险人身故或全残时所在保单年度的年度基本保险金额",
                 "nongyin_life": "金额较大者给付身故保险金",
                 "xintai_life": "按以下三项金额的较高者给付身故或全残保险金"}[rule]
        trigger = {"guohua_life": "最后一个保险费约定支付日后", "xintai_life": "交费期满日（含）后",
                   "nongyin_life": "交费期间届满之后"}[rule]
        death = _evidence("terms", page, quote, f"取累计实交保费乘比例和现金价值较大值，成年且{trigger}再纳入{growth_text}取大。{ages}")

    evidence = {}
    for index, label in enumerate(labels):
        if index == 0:
            entry = _evidence("brochure", case_page, label, "从首年到保险期间或披露年域的最后年度")
        elif "年龄" in label:
            entry = _evidence("brochure", case_page, label, "原始投保年龄 + 保单年度" + (" − 1" if rule == "nongyin_life" else ""))
        elif "现金价值" in label:
            if product.cash_basis == "basic_amount":
                quote, formula = "每1000元基本保险金额对应的保单年度末现金价值", "基本保险金额 × 当年现金价值原格 ÷ 1000"
            else:
                basis = "每百元" if product.rate_unit == 100 else "每1000元"
                quote = "年末现金价值"
                if rule == "xinhua_life":
                    quote = "一次交清或年交保险费：1000元"
                elif rule == "xinhua_endowment":
                    quote = "一次交清保险费：1000元"
                elif rule == "xintai_life":
                    quote = "每1000元趸交或年交保费"
                formula = f"每期保险费 × 所选条件下{basis}保费的当年现金价值原格 ÷ {product.rate_unit}"
            entry = _evidence("cash", 1, quote, formula)
        elif "满期" in label:
            guohua = rule == "guohua_endowment"
            quote = "按本合同基本保险金额给付满期保险金" if guohua else "按基本保险金额给付满期生存保险金"
            entry = _evidence("terms", 3 if guohua else 1, quote, "保险期间届满时给付基本保险金额，其他年度为0")
        elif "意外伤害" in label:
            entry = transportation
        elif "身故" in label:
            entry = death
        elif "关爱护理" in label:
            entry = _evidence("terms", 4, "本合同基本保险金额的2.5%给付关爱护理保险金",
                              "在年满80周岁的首个保单周年日之前进入条款约定状态，观察期结束仍符合条件时按基本保险金额乘2.5%给付")
        elif "护理" in label:
            entry = _evidence("terms", 4, "观察期结束时本合同的有效保险金额",
                              f"成年前取累计交费和现金价值较大值；成年后按年龄比例计算实交保费，最后交费日后首个保单周年日之后再纳入{growth_text}。适用观察期及未满6周岁条件。{ages}")
        elif "累计" in label:
            entry = _evidence("brochure", case_page, label, "每期保险费 × min(保单年度, 交费年数)")
        elif "保费" in label or "保险费" in label:
            entry = _evidence("brochure", case_page, label, "交费期内每年支付约定保费，期满无应交金额")
        elif "年度保险金额" in label:
            entry = _evidence("terms", 3, "基本保险金额乘以下表所对应的系数", growth_text)
        else:
            entry = _evidence("rate", 1, "年交保险费1000 元对应的基本保险金额", "每期保险费 × 基本保险金额原格 ÷ 1000")
        evidence[str(index)] = entry
    return evidence


def _display(value):
    if isinstance(value, Decimal):
        return int(value.to_integral_value(rounding=ROUND_HALF_UP))
    return value


def _json_number(value):
    return int(value) if value == value.to_integral_value() else float(value)


def compute(pid, material_root, request):
    product = _product(pid)
    rates, cash_cells, brochures = _data(pid, Path(material_root).resolve())
    condition = _condition(request)
    if condition not in rates:
        raise ValueError("所选性别、投保年龄、交费年数及保险期间没有有效的基础费率格")
    premium = _decimal(request.get("premium"), "每期保险费")
    if premium <= 0:
        raise ValueError("每期保险费须大于0")
    if request.get("frequency") is not None:
        raise ValueError("该产品无年领或月领选项")
    rate = rates[condition]
    basic = premium * rate.amount / product.rate_unit
    terms = _terms(rates)
    table = next((table for table in brochures if _condition(_example(table, terms)) == condition), brochures[0])
    labels = table["cols"]
    headers = [label.split("/") for label in labels]
    evidence = _column_evidence(product, labels, table["page"])
    basic_source = rate.source("rate", f"每期保险费 × 同条件的基本保险金额原格 ÷ {product.rate_unit}")
    years = product.last_age - condition.age if condition.term == "终身" else int(condition.term)
    rows, gaps, sources = [], {}, {}
    cash_column = next(index for index, label in enumerate(labels) if "现金价值" in label)
    for year in range(1, years + 1):
        cell = cash_cells[condition].get(year)
        amount = None if cell is None else cell.amount
        cash = None
        if amount is not None:
            basis = basic if product.cash_basis == "basic_amount" else premium
            cash = basis * amount / product.rate_unit
        values = _benefits(product, condition, year, years, premium, basic, cash)
        rows.append([_display(value) for value in values])
        for column, value in enumerate(values):
            key = f"{year}:{column}"
            label = labels[column]
            if value is None:
                gaps[key] = f"第{year}年同版现价表没有所选条件的可用年末现金价值，无法确定{label}。"
            if column == cash_column and cell is not None:
                sources[key] = cell.source("cash", evidence[str(column)]["formula"])
            if ("满期" in label and year == years) or label == "基本保险金额":
                sources[key] = basic_source
            if year == years and product.rule == "guohua_endowment" and label == "身故保险金":
                sources[key] = _evidence("brochure", table["page"], "数据显示为给付满期保险金后的保险利益", "按说明书满期年度本列显示0")
    return dict(headers=headers, rows=rows, notes=_notes(product, condition.term), gaps=gaps, evidence=evidence,
                sources=sources, basic_amount=_json_number(basic), premium=_json_number(premium), basic_amount_source=basic_source)
