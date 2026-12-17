"""Whole life, endowments and pensions from the verified December 12 batch."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from functools import lru_cache
import gzip
import json
from pathlib import Path


PRODUCT_IDS = tuple("509 522 523 524 525 527 539 540 543 544 545".split())
FIXED_TERMS = {"509", "522", "545"}
PENSION_END_AGES = {"527": 106, "543": 105}
PICC_LIFE = {"523", "524", "525"}
TAIPING_LIFE = {"539", "540"}
PREMIUM_BY_AMOUNT = "544"
SEX = {"男": "male", "女": "female"}
ZERO = Decimal(0)
THOUSAND = Decimal(1000)
TEN_THOUSAND = Decimal(10000)
GROWTH = Decimal("1.025")
ACCIDENT_CAP = Decimal(20_000_000)
CASH_GAP = "同版现金价值原表未披露此条件及年度金额"
MONTHLY_CASH_GAP = "同版现金价值表未标明可用于按月领取，说明书只披露按年领取案例"


@dataclass(frozen=True)
class Cell:
    value: Decimal
    page: int
    location: tuple[int, int, int]
    raw: str

    def source(self, kind):
        segment, row, column = self.location
        return {"kind": kind, "page": self.page, "segment": segment, "row": row,
                "column": column, "raw": self.raw}


def _tsv(path):
    with gzip.open(path, "rt", encoding="utf8") as stream:
        for line in stream:
            yield line.rstrip("\r\n").split("\t")


@lru_cache(maxsize=16)
def _rates(pid, root):
    if pid not in PRODUCT_IDS:
        raise ValueError(f"本组未接入产品 {pid}")
    expected_kind = "premium" if pid == PREMIUM_BY_AMOUNT else "basic"
    result = {}
    for kind, sex, age, pay, term, _, raw, page, _, _, location in _tsv(
        root / "rate-revision" / pid / "rate.rows.tsv.gz"
    ):
        if not raw or kind != expected_kind:
            continue
        key = (SEX[sex], int(age), int(pay), term)
        if key in result:
            raise ValueError(f"同版费率表包含重复条件 {key}")
        result[key] = Cell(Decimal(raw), int(page), tuple(map(int, location.split(":"))), raw)
    return result


@lru_cache(maxsize=16)
def _cash(pid, root):
    result = {}
    for kind, term, pay, age, sex, year, raw, page, location in _tsv(
        root / "candidates" / pid / "cash.rows.tsv.gz"
    ):
        if kind != "main" or not raw:
            continue
        key = (SEX[sex], int(age), int(pay), term)
        annual = result.setdefault(key, {})
        year = int(year)
        if year in annual:
            raise ValueError(f"同版现金价值表包含重复条件 {key} 第{year}年")
        annual[year] = Cell(Decimal(raw), int(page), tuple(map(int, location.split(":"))), raw)
    return result


@lru_cache(maxsize=16)
def _cases(pid, root):
    file = root / "candidates" / pid / "brochure.semantics.json"
    return json.loads(file.read_text(encoding="utf8"))


def _option_fields(key):
    return dict(zip(("sex", "age", "pay", "term"), key, strict=True))


def _case_options(pid, case):
    source = case["conditions"]
    if pid in PENSION_END_AGES:
        term = source["pension_start_age"]
    else:
        term = source.get("term", "终身").removesuffix("年")
    pay = 1 if source["single_premium"] else int(source["pay_years"])
    options = _option_fields((SEX[source["sex"]], int(source["age"]), pay, term))
    if pid == PREMIUM_BY_AMOUNT:
        options["basic_amount"] = int(source["basic_amount_yuan"])
    else:
        options["premium"] = int(source["stated_premium_yuan"])
    if pid in PENSION_END_AGES:
        options["frequency"] = "annual" if source["pension_frequency"] == "按年领取" else "monthly"
    return options


def _notes(pid):
    notes = ["按保单持续有效、足额交费、无欠款和无减保演示。表内各身故、全残和满期金额按其各自成立情景列示。"]
    if pid not in FIXED_TERMS and pid not in PENSION_END_AGES:
        notes.append("合同保障终身，逐年演示至同版现价表提供的可演示年限。")
    if pid in PENSION_END_AGES:
        notes.append("月领金额按保单年度汇总，首领行含第一笔，完整续领年度含12笔，期满行含届满前11笔；同版现价未明确月领适用。")
    if pid == "527":
        notes.append("首领年度按说明书并列起领前的年末退保现价和领取当年养老年金后的身故金；条款规定实际起领日起现价为零。")
    if pid == "543":
        notes.append("现价不含当年应领取的养老年金。说明书最后一年度列示满期给付，退保金另依现价表。")
    if pid == "509":
        notes.append("退保金按说明书口径包含同年度末生存给付，现价列不含该给付。")
    if pid in {"524", "525", "539", "540", "544", "545"}:
        notes.append("意外保障列为相应合同事故下的额外利益，事故口径和给付条件见引文。")
    if pid == PREMIUM_BY_AMOUNT:
        notes.append("以基本保额查保费，按基本保额取得现金价值。第1年身故或全残表值以等待期后情景演示。")
    return notes


def spec(pid, material_root):
    root = Path(material_root)
    axes = sorted(_rates(pid, root))
    terms = {}
    for term in sorted({key[-1] for key in axes}, key=lambda value: int(value) if value.isdigit() else value):
        if pid in PENSION_END_AGES:
            terms[term] = {"kind": "to_age", "age": PENSION_END_AGES[pid], "label": f"{term} 岁起领"}
        elif pid in FIXED_TERMS:
            terms[term] = {"kind": "fixed", "years": int(term)}
        else:
            terms[term] = {"kind": "whole_life"}
    result = {
        "axes": [_option_fields(key) for key in axes],
        "examples": [_case_options(pid, case) for case in _cases(pid, root)],
        "terms": terms,
        "notes": _notes(pid),
    }
    if pid in PENSION_END_AGES:
        result.update(term_label="养老年金起领年龄", frequencies=["annual", "monthly"])
    return result


def _amount(request, field):
    try:
        value = Decimal(str(request[field]))
    except (KeyError, ValueError, InvalidOperation):
        raise ValueError(f"{field} 必须为正金额") from None
    if not value.is_finite() or value <= ZERO:
        raise ValueError(f"{field} 必须为正金额")
    return value


def _request(pid, rates, request):
    sex, age, pay, term = (request.get(field) for field in ("sex", "age", "pay", "term"))
    key = (sex, age, pay, term)
    if (not isinstance(sex, str) or not isinstance(term, str)
            or type(age) is not int or type(pay) is not int or key not in rates):
        raise ValueError("该性别、投保年龄、交费期和期限组合在原件无有效费率")
    frequency = request.get("frequency", "annual")
    if frequency not in ("annual", "monthly") or frequency == "monthly" and pid not in PENSION_END_AGES:
        raise ValueError("该产品不支持此领取频率")
    rate = rates[key]
    if pid == PREMIUM_BY_AMOUNT:
        basic = _amount(request, "basic_amount")
        premium = basic * rate.value / TEN_THOUSAND
    else:
        premium = _amount(request, "premium")
        basic = premium * rate.value / THOUSAND
    return key, frequency, basic, premium, rate


def _coefficient(age):
    if age < 18:
        return Decimal(1)
    if age < 41:
        return Decimal("1.6")
    if age < 61:
        return Decimal("1.4")
    return Decimal("1.2")


def _max(*amounts):
    return None if None in amounts else max(amounts)


def _plus(*amounts):
    return None if None in amounts else sum(amounts)


def _policy_age_end(pid, key, annual):
    _, issue_age, _, term = key
    if pid in FIXED_TERMS:
        return issue_age + int(term)
    if pid in PENSION_END_AGES:
        return PENSION_END_AGES[pid]
    return issue_age + max(annual, default=106 - issue_age)


def _pension_cash(pid, age_end, start, frequency, lookup, cell):
    if frequency == "annual":
        return lookup, cell, CASH_GAP
    if pid == "527" and age_end > start:
        return ZERO, None, CASH_GAP
    return None, None, MONTHLY_CASH_GAP


def _pension_benefits(pid, age_end, start, end, basic, previous_payouts, paid, cv, monthly):
    monthly_coefficient = Decimal("0.085" if pid == "527" else "0.084")
    if not monthly:
        payment = basic if start <= age_end < end else "-"
    elif age_end < start:
        payment = "-"
    else:
        months = 1 if age_end == start else 11 if age_end == end else 12
        payment = basic * monthly_coefficient * months
    if pid == "543":
        return payment, basic + paid if age_end == end else "-", _max(cv, paid), cv
    total_pension_paid = previous_payouts + (payment if payment != "-" else ZERO)
    death = _max(cv, paid) if age_end < start else max(ZERO, paid - total_pension_paid)
    return payment, death, cv


def _benefits(pid, year, age_end, end_age, pay, basic, paid, cv):
    at_end = age_end == end_age
    attained_age = age_end - 1
    if pid in FIXED_TERMS:
        death = _max(cv, paid * _coefficient(attained_age))
        if pid == "509":
            survival = basic if at_end else ZERO
            return death, survival, cv, _plus(cv, survival)
        maturity = basic if at_end else "-"
        if pid == "522":
            return maturity, death, cv
        train = basic if age_end >= 18 else "-"
        return maturity, death, train, cv
    if pid == PREMIUM_BY_AMOUNT:
        return basic, basic, basic / 10 if year <= 10 else "-", cv

    effective = basic * GROWTH ** (year - 1)
    weighted = paid * _coefficient(max(18, attained_age))
    if age_end < 18:
        death = _max(paid, cv)
    elif pay == 1 or year > pay:
        death = _max(weighted, effective, cv)
    elif pid in TAIPING_LIFE:
        death = weighted
    else:
        death = _max(weighted, cv)
    if pid == "523":
        return effective, death, cv
    if pid in {"524", "525"}:
        train = basic if age_end >= 18 else "-"
        return effective, death, train, basic, basic, cv
    if pid == "539":
        return death, min(effective, ACCIDENT_CAP) if 18 <= age_end < 80 else ZERO, cv
    return death, min(basic, ACCIDENT_CAP) if 18 <= age_end < 70 else ZERO, cv


def _evidence(kind, page, quote, formula):
    return {"kind": kind, "page": page, "quote": quote, "formula": formula}


def _terms(page, quote, formula):
    return _evidence("terms", page, quote, formula)


def _cash_column(pid):
    return {
        "509": 6, "522": 6, "523": 6, "524": 9, "525": 9, "527": 6,
        "539": 6, "540": 6, "543": 7, "544": 7, "545": 7,
    }[pid]


def _formula_evidence(pid, brochure_page):
    cash_formula = (
        "以基本保额为基数，按性别、年龄、交费期、期限及年度查现价格，再乘基本保额÷10000。"
        if pid == PREMIUM_BY_AMOUNT else
        "按性别、投保年龄、交费期、期限或起领年龄及年度查现价格，再乘每期保费÷1000。"
    )
    if pid == "509":
        cash_formula += " 原件不含年度末生存给付。"
    if pid in PENSION_END_AGES:
        cash_formula += " 月领未确认同表适用。"
    result = {
        "0": _evidence("brochure", brochure_page, "保单年度", "首个保单年度记为1，之后逐年递增。"),
        "1": _evidence("brochure", brochure_page, "年龄", "年末年龄＝投保年龄＋年度数。"),
        "2": _evidence("brochure", brochure_page, "年度保险费", "交费期等额缴纳每期保费；趸交只缴纳一次。"),
        "3": _evidence("brochure", brochure_page, "累计保险费", "每期保费×实际已交期数。"),
        str(_cash_column(pid)): _evidence("cash", 1, "现金价值", cash_formula),
    }
    ratio = "到达年龄＝投保年龄＋年度数−1，未满18岁、18–40岁、41–60岁、61岁起系数分别为100%、160%、140%、120%。"
    if pid in FIXED_TERMS:
        death = _terms(3, "累计已交纳的本合同的保险费" if pid == "509" else "被保险人身故或全残时本合同的现金价值",
                       "取年度末现价和累计已交保费×年龄系数的较大值。" + ratio)
        maturity = _terms(3, "生存保险金的数额为本合同的基本保险金额" if pid == "509" else "按本合同的基本保险金额给付满期保险金",
                          "保险期满给付基本保额。")
        if pid == "509":
            result.update({"4": death, "5": maturity, "7": _evidence(
                "brochure", brochure_page, "退保金", "原演示年度末退保金为不含生存给付的现价加当年生存给付。")})
        else:
            result.update({"4": maturity, "5": death})
            if pid == "545":
                result["6"] = _terms(4, "被保险人于年满 18 周岁（含）之后", "满18周岁后符合合同客运列车意外全残或身故，额外给付基本保额。")
    elif pid in PENSION_END_AGES:
        monthly_rate = "0.085" if pid == "527" else "0.084"
        result["4"] = _terms(4, "按本合同基本保险金额给付养老年金",
                             f"自约定起领日起按年给付基本保额，或按月给付基本保额×{monthly_rate}，每年度内合计。")
        if pid == "527":
            result["5"] = _terms(4, "与我们已给付的养老年金总和的差",
                                 "起领前取现价与已交保费较大值；起领后取累计保费扣除累计领取养老年金，最低为零。")
        else:
            result["5"] = _terms(4, "按本合同的基本保险金额与保险期间届满", "期满给付基本保额＋累计已交保费。")
            result["6"] = _terms(4, "我们按以下两者中的较大者给付身故保险金", "取年度末现价和累计已交保费的较大值。")
    elif pid == PREMIUM_BY_AMOUNT:
        result["2"] = _evidence("rate", 1, "每万元基本保险金额对应的一次性支付或年交保险费",
                                "查询指定条件下的保费率，以保额÷10000乘费率；交费完毕后当年交费以横线表示。")
        result.update({
            "4": _terms(3, "我们按基本保险金额给付身", "等待期后符合身故或全残责任时给付基本保额。"),
            "5": _terms(4, "按基本保险金额给付列车意外身故或全残保险金",
                        "符合合同客运列车意外身故或全残责任时额外给付基本保额。"),
            "6": _terms(4, "按基本保险金额的 10%给付猝死关爱保险金",
                        "等待期后且第10个保单年生效对应日零时前，符合猝死情形时额外给付基本保额×10%。"),
        })
    else:
        effective_formula = "首年为基本保额，按基本保额×1.025^(年度数−1)逐年演示。"
        death_tail = "趸交或交费期满后，另将有效保额纳入取大。" + ratio
        if pid in PICC_LIFE:
            result["4"] = _terms(3 if pid == "523" else 4, "以 2.5%年复利形式增加", effective_formula)
            result["5"] = _terms(4 if pid == "523" else 5, "交费期间外，我们按以下三项中的较大者",
                                 "未满18岁取已交保费和现价的较大值；成人期交未满取年龄系数乘已交保费与现价较大值。" + death_tail)
            if pid != "523":
                result.update({
                    "6": _terms(5, "被保险人于年满 18 周岁（含）之后", "满18岁，符合本合同客运交通事故条件，额外给付基本保额。"),
                    "7": _terms(5, "被保险人以乘客身份乘坐客运民航班机", "符合合同客运民航班机事故条件，额外给付基本保额。"),
                    "8": _terms(5, "八种重大自然灾害", "符合合同八种重大自然灾害事故条件，额外给付基本保额。"),
                })
        else:
            result["4"] = _terms(4, "保险人身故时已交保险费与给付系数的乘积给付身故保险金",
                                 "未满18岁取已交保费和现价的较大值；成人在期交期间内按年龄系数乘已交保费。" + death_tail)
            if pid == "539":
                result["5"] = _terms(4, "按被保险人身故时本合同的有效保险金额",
                                     "年满18岁至未满80岁期间发生符合条件的航空或高铁事故，额外给付有效保额，限人民币2000万元。" + effective_formula)
            else:
                result["5"] = _terms(4, "按被保险人身故时本合同的基本保险金额",
                                     "年满18岁至未满70岁期间发生符合条件的重大自然灾害事故，额外给付基本保额，限人民币2000万元。")
    return result


def _display(amount):
    if isinstance(amount, Decimal):
        return int(amount.quantize(Decimal(1), rounding=ROUND_HALF_UP))
    return amount


def compute(pid, material_root, request):
    root = Path(material_root)
    key, frequency, basic, premium, rate = _request(pid, _rates(pid, root), request)
    _, age, pay, term = key
    annual = _cash(pid, root).get(key, {})
    end_age = _policy_age_end(pid, key, annual)
    first_case = _cases(pid, root)[0]
    headers = [[column] if column.startswith("航空/高铁") else column.split("/") for column in first_case["cols"]]
    monthly = frequency == "monthly"
    if monthly:
        headers[4][-1] = "年度养老年金（月领汇总）"
    cash_column = _cash_column(pid)
    evidence = _formula_evidence(pid, first_case["page"])
    amount_source = rate.source("rate")
    amount_source["formula"] = (
        "每期保费＝原费率×基本保额÷10000；基本保额为用户输入。"
        if pid == PREMIUM_BY_AMOUNT else "基本保额＝原费率×每期保费÷1000。"
    )
    notes = _notes(pid)
    cv_factor = basic / TEN_THOUSAND if pid == PREMIUM_BY_AMOUNT else premium / THOUSAND
    rows, gaps, sources = [], {}, {}
    pensions_paid = ZERO
    for year in range(1, end_age - age + 1):
        age_end = age + year
        paid = premium * min(pay, year)
        in_year = premium if year <= pay else ZERO if pid in {"509", "539", "540"} else "-"
        cell = annual.get(year)
        cv = cell.value * cv_factor if cell else None
        missing_reason = CASH_GAP
        if pid in PENSION_END_AGES:
            start = int(term)
            cv, cell, missing_reason = _pension_cash(pid, age_end, start, frequency, cv, cell)
            benefits = _pension_benefits(pid, age_end, start, end_age, basic, pensions_paid, paid, cv, monthly)
            if benefits[0] != "-":
                pensions_paid += benefits[0]
        else:
            benefits = _benefits(pid, year, age_end, end_age, pay, basic, paid, cv)
        row = (year, age_end, in_year, paid, *benefits)
        if cell is not None:
            sources[f"{year}:{cash_column}"] = cell.source("cash")
        if pid == PREMIUM_BY_AMOUNT and year <= pay:
            sources[f"{year}:2"] = rate.source("rate")
        for column, value in enumerate(row):
            if value is None:
                gaps[f"{year}:{column}"] = missing_reason
        rows.append([_display(value) for value in row])
    return {
        "headers": headers, "rows": rows, "notes": notes, "gaps": gaps,
        "evidence": evidence, "sources": sources, "basic_amount": float(basic),
        "basic_amount_source": amount_source, "premium": float(premium),
    }
