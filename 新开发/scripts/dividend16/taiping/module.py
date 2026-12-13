"""Annual illustrations bound to the verified 2026-12-12 materials."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from functools import lru_cache
import gzip
import json
from pathlib import Path


PENSION = "528"
CARING = "538"
TRAFFIC = "541"
LIFE = "542"
BLESSING = "e45a119e-54de-4799-9afb-cfa1f315f107"
TERM_BY_PRODUCT = {CARING: "105", TRAFFIC: "终身", LIFE: "终身", BLESSING: "105"}
ADDITION = {CARING, TRAFFIC}
PRODUCT_IDS = (PENSION, CARING, TRAFFIC, LIFE, BLESSING)
SEX = {"男": "male", "女": "female"}
ZERO = Decimal(0)
THOUSAND = Decimal(1000)
GROWTH = Decimal("1.02")
CAP_TRAFFIC = Decimal(20_000_000)

ESTIMATED_DIVIDEND = (
    "非保证演示采用本说明书的同一参考案例；逐年红利按本年累计已交保费与参考案例的比率、"
    "以及分红假设百分比缩放。换条件或未披露年度为估算。"
)


@dataclass(frozen=True)
class Cell:
    value: Decimal
    page: int
    location: tuple[int, int, int]
    raw: str

    def evidence(self, kind):
        segment, row, column = self.location
        return {"kind": kind, "page": self.page, "segment": segment, "row": row,
                "column": column, "raw": self.raw}


@dataclass(frozen=True)
class Example:
    key: tuple[str, int, int, str]
    premium: Decimal
    page: int
    headers: tuple[tuple[str, ...], ...]
    rows: dict[int, tuple[int, tuple[str, ...]]]

    def anchor(self, year, column):
        row_index, row = self.rows[year]
        return {"kind": "brochure", "page": self.page, "row": row_index,
                "column": column, "raw": row[column]}


def _rows(path):
    with gzip.open(path, "rt", encoding="utf8") as source:
        for line in source:
            yield line.rstrip("\r\n").split("\t")


@lru_cache(maxsize=16)
def _rates(pid, material_root):
    if pid not in PRODUCT_IDS:
        raise ValueError(f"本模块未接入产品 {pid}")
    result = {}
    for kind, sex, age, pay, term, _, raw, page, _, _, location in _rows(
        material_root / "rate-revision" / pid / "rate.rows.tsv.gz"
    ):
        if not raw or kind != "basic":
            continue
        key = SEX[sex], int(age), int(pay), TERM_BY_PRODUCT.get(pid, term)
        cell = Cell(Decimal(raw), int(page), tuple(map(int, location.split(":"))), raw)
        if key in result:
            raise ValueError(f"费率组合存在重复格 {pid} {key}")
        result[key] = cell
    return result


@lru_cache(maxsize=16)
def _cash(pid, material_root):
    result = {}
    for kind, term, pay, age, sex, year, raw, page, location in _rows(
        material_root / "candidates" / pid / "cash.rows.tsv.gz"
    ):
        if not raw:
            continue
        key = (kind, (SEX[sex], int(age), int(pay), term), int(year))
        cell = Cell(Decimal(raw), int(page), tuple(map(int, location.split(":"))), raw)
        if key in result:
            raise ValueError(f"现价组合存在重复格 {pid} {key}")
        result[key] = cell
    return result


@lru_cache(maxsize=16)
def _example(pid, material_root):
    path = material_root / "candidates" / pid / "brochure.semantics.json"
    case, = json.loads(path.read_text(encoding="utf8"))
    conditions = case["conditions"]
    term = TERM_BY_PRODUCT.get(pid, conditions.get("pension_start_age"))
    return Example(
        key=(SEX[conditions["sex"]], int(conditions["age"]), int(conditions["pay_years"]), term),
        premium=Decimal(conditions["stated_premium_yuan"]),
        page=case["page"],
        headers=tuple(tuple(column.split("/")) for column in case["cols"]),
        rows={int(row[0]): (index, tuple(row)) for index, row in enumerate(case["rows"])},
    )


def _methods(pid):
    if pid in ADDITION:
        return [
            {"id": "addition", "label": "增额红利", "page": 3,
             "quote": "年度红利以增加累积红利保险金额的方式实现"}
        ]
    page = {PENSION: 3, LIFE: 3, BLESSING: 2}[pid]
    quote = (
        "红利保留在本公司以年复利方式累积生息"
        if pid == PENSION else "红利留存在本公司，按我们公布的现金红利累积生息利率累积生息"
    )
    return [
        {"id": "cash", "label": "现金领取", "page": page, "quote": "现金领取"},
        {"id": "accumulate", "label": "累积生息", "page": page, "quote": quote},
    ]


def _notes(pid, method):
    notes = [ESTIMATED_DIVIDEND, "假定保单有效、足额交费、无减保、无欠款。金额按元四舍五入。"]
    if pid == PENSION:
        notes.append("起领年龄是费率选择维度，保险期间至被保险人满106周岁后的首个保单年生效对应日。")
    if pid in {TRAFFIC, LIFE}:
        notes.append("终身保障。逐年表演示至现价原表列明的年末年龄106周岁。")
    if pid in ADDITION:
        notes.append("红利利益中的保障金额含保证利益及年度增额；终了红利随实际经营情况确定，原件未披露金额。")
    if method == "accumulate":
        notes.append("使用同版说明书连续年度红利和累积余额推算的统一演示基准，实际利率以保司公告为准。")
    if method == "cash":
        notes.append("现金领取每年领取当年现金红利，累计领取金额不计息。")
    return notes


def spec(pid, material_root):
    material_root = Path(material_root)
    rates = _rates(pid, material_root)
    example = _example(pid, material_root)
    default = "addition" if pid in ADDITION else "accumulate"
    request = dict(zip(("sex", "age", "pay", "term"), example.key))
    request.update(premium=int(example.premium), method=default, factor=100, interest=None)
    result = {
        "examples": [request],
        "axes": [dict(zip(("sex", "age", "pay", "term"), key)) for key in sorted(rates)],
        "distribution": "增额红利" if pid in ADDITION else "现金红利",
        "methods": _methods(pid),
        "default": default,
        "notes": _notes(pid, default),
    }
    if pid == PENSION:
        result["defaultSource"] = "illustration"
        result["pension_frequencies"] = ["annual", "monthly"]
        result["examples"][0]["frequency"] = "annual"
        result["notes"].append("示例按年领取；可输入 frequency=monthly 选择按月领取。")
    else:
        result["defaultSource"] = "sole_method" if pid in ADDITION else "contract"
    return result


def _number(value, name):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f"{name} 必须为数字") from None
    if not number.is_finite():
        raise ValueError(f"{name} 必须为有限数字")
    return number


def _check_request(pid, rates, request):
    for field in ("age", "pay"):
        if type(request.get(field)) is not int:
            raise ValueError(f"{field} 必须为整数")
    key = request.get("sex"), request["age"], request["pay"], request.get("term")
    if not all(isinstance(value, str) for value in (key[0], key[3])) or key not in rates:
        raise ValueError("该性别、年龄、交费期和期限组合没有可用的原件费率")
    premium = _number(request.get("premium"), "保费")
    if premium <= 0:
        raise ValueError("保费必须大于零")
    factor = _number(request.get("factor", 100), "分红假设百分比")
    if not ZERO <= factor <= 200 or factor != factor.to_integral_value():
        raise ValueError("分红假设百分比应为 0–200 的整数")
    method = request.get("method", "addition" if pid in ADDITION else "accumulate")
    if method not in [item["id"] for item in _methods(pid)]:
        raise ValueError("该产品不支持该红利方式")
    interest = request.get("interest")
    if interest is not None:
        if method != "accumulate":
            raise ValueError("累息利率仅可用于累积生息")
        interest = _number(interest, "累息利率")
        if not ZERO <= interest <= 1:
            raise ValueError("累息利率应为 0–1 的小数")
    frequency = request.get("frequency", "annual")
    if frequency not in ("annual", "monthly") or pid != PENSION and frequency != "annual":
        raise ValueError("该产品不支持该领取频率")
    example_index = request.get("example", 0)
    if type(example_index) is not int or example_index != 0:
        raise ValueError("该产品只提供第一个参考案例")
    return key, premium, factor, method, interest, frequency


def _output_amount(value):
    if isinstance(value, Decimal):
        return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return value


def _blend(left, right, position):
    if not left or not right:
        return left + (right - left) * position
    return left * (right / left) ** position


@lru_cache(maxsize=128)
def _dividends(pid, material_root, last_year, baseline_rate=None):
    example = _example(pid, material_root)
    if pid in ADDITION:
        flow_column, balance_column = example.headers.index(("红利利益", "当年度红利")), None
        total_column = flow_column + 1
    else:
        flow_column = {PENSION: 9, LIFE: 7, BLESSING: 9}[pid]
        balance_column = flow_column + 2 if pid != PENSION else flow_column + 1

    anchors = {year: Decimal(row[flow_column]) for year, (_, row) in example.rows.items()}
    years = sorted(anchors)
    flows = {1: anchors[1]}
    for left, right in zip(years, years[1:]):
        length = right - left
        intermediate = {
            year: _blend(anchors[left], anchors[right], Decimal(year - left) / length)
            for year in range(left + 1, right)
        }
        if pid in ADDITION and intermediate:
            previous_total = Decimal(example.rows[left][1][total_column])
            next_total = Decimal(example.rows[right][1][total_column])
            required = next_total - previous_total - anchors[right]
            estimated = sum(intermediate.values())
            if required < 0 or estimated == 0 and required != 0:
                raise ValueError(f"说明书年度红利和累积增额无法衔接 {pid} {left}–{right}年")
            if estimated:
                intermediate = {year: value * required / estimated for year, value in intermediate.items()}
        flows.update(intermediate)
        flows[right] = anchors[right]
    for year in range(years[-1] + 1, last_year + 1):
        flows[year] = flows[years[-1]]

    rates = {}
    if baseline_rate is not None:
        return flows, dict.fromkeys(range(1,last_year+1), baseline_rate), flow_column, balance_column
    if balance_column is not None:
        for left, right in zip(years, years[1:]):
            opening = Decimal(example.rows[left][1][balance_column])
            closing = Decimal(example.rows[right][1][balance_column])
            rate = _implied_rate(opening, closing, [flows[year] for year in range(left + 1, right + 1)])
            for year in range(left + 1, right + 1):
                rates[year] = rate
        for year in range(years[-1] + 1, last_year + 1):
            rates[year] = rates[years[-1]]
    return flows, rates, flow_column, balance_column


def _implied_rate(opening, target, flows):
    """Find the constant yearly rate that connects two disclosed balances."""
    def closing(rate):
        balance = opening
        for flow in flows:
            balance = balance * (1 + rate) + flow
        return balance

    low, high = ZERO, Decimal(1)
    if closing(low) > target or closing(high) < target:
        return None
    for _ in range(48):
        middle = (low + high) / 2
        if closing(middle) < target:
            low = middle
        else:
            high = middle
    return (low + high) / 2


def _strict_max(*amounts):
    return None if None in amounts else max(amounts)


def _life_death(amount, paid, cash, age_in_year, year, pay):
    if age_in_year < 18:
        return _strict_max(paid, cash)
    coefficient = Decimal("1.6" if age_in_year <= 40 else "1.4" if age_in_year <= 60 else "1.2")
    base = paid * coefficient
    if pay == 1 or year > pay:
        return _strict_max(base, amount * GROWTH ** (year - 1), cash)
    return _strict_max(base, cash)


def _pension_benefits(age_end, start, frequency, basic, paid, cash):
    payment = basic if frequency == "annual" else basic * Decimal("0.085")
    if age_end >= 85:
        death = ZERO
    elif age_end >= start:
        payment_dates_remaining = 84 - age_end
        if frequency == "monthly":
            payment_dates_remaining = (85 - age_end) * 12 - 1
        death = _strict_max(cash, payment * payment_dates_remaining)
    else:
        death = _strict_max(cash, paid)
    if start <= age_end < 106:
        if frequency == "monthly" and age_end > start:
            payment *= 12
        return payment, death
    return "-", death


def _caring_benefits(year, age, last_year, pay, amount, paid, cash):
    caring_year = (66 if age < 36 else 88) - age
    special = amount * 5 if year == 5 else ZERO
    survival = amount if 5 <= year <= last_year else ZERO
    care = paid if caring_year == year else ZERO
    death = _strict_max(paid, cash) if year < caring_year else cash
    return special, survival, care, death, cash


def _add_source(sources, year, column, cell, kind="cash", related=None):
    if cell is not None:
        source = cell.evidence(kind)
        if related is not None:
            source["related"] = [related.evidence("cash")]
        sources[f"{year}:{column}"] = source


def _evidence(kind, page, quote, formula):
    return {"kind": kind, "page": page, "quote": quote, "formula": formula}


def _cash_evidence(pid):
    quote = "每1000元一次性支付或年交保险费" if pid == PENSION else "每1000元趸交保险费"
    return _evidence("cash", 1, quote,
                     "按投保年龄、性别、交费期和适用期限查年度末现价格，乘本期保费÷1000。")


def _guarantee_evidence(pid):
    if pid == PENSION:
        return {
            "4": _evidence("terms", 4, "按本合同基本保险金额给付养老年金",
                           "达到约定起领年龄后按年给付基本保额；月领每月为基本保额×0.085。"),
            "5": _evidence("terms", 4, "我们按以下两者中的较大者给付身故保险金",
                           "起领前 max(年末现价, 累计保费)；起领后保证期内 max(年末现价, 尚未给付的保证养老年金)；保证期满为零。"),
            "6": _cash_evidence(pid),
        }
    if pid == CARING:
        return {
            "4": _evidence("terms", 4, "按当日本合同基本保险金额和累积红利保险金额两者之和的500%",
                           "第5周年特别生存金等于5倍基本保额。"),
            "5": _evidence("terms", 4, "两者之和的100%给付生存保险金",
                           "第5周年起，每周年生存保险金等于基本保额。"),
            "6": _evidence("terms", 4, "按本合同的年交保险费与交费年期数",
                           "投保未满36岁者在66岁周年给付；其余在88岁周年给付。给付额为保费×交费年期数。"),
            "7": _evidence("terms", 4, "按以下两项金额中的较大者给付身故保险金",
                           "特别关爱金对应周年前 max(已交保费, 年末现价)，关爱金领取后按年末现价。"),
            "8": _cash_evidence(pid),
        }
    if pid == BLESSING:
        return {
            "4": _evidence("terms", 3, "我们按当日本合同的基本保险金额给付生存保险金",
                           "第5个保单周年起至期满前每周年给付基本保额。"),
            "5": _evidence("terms", 4, "按本合同期满时的已交保险费给付祝福金",
                           "期满给付保费×交费年期数。"),
            "6": _evidence("terms", 4, "按被保险人身故时以下两项金额中的较大者给付",
                           "max(累计已交保费, 年末现价)。"),
            "7": _cash_evidence(pid),
        }
    result = {
        "4": _evidence("terms", 4, "若被保险人身故时到达年龄小于等于 40 周岁",
                       "到达年龄为投保年龄+年度−1。未满18岁 max(已交保费, 年末现价)；其余采用年龄系数160%/140%/120%，"
                       "趸交或交费期满后另将基本保额×1.02^(年度−1)纳入取大。"),
    }
    if pid == TRAFFIC:
        result["5"] = _evidence("terms", 5, "按被保险人身故时本合同的有效保险金额给付公共交通意外身故保险金",
                                "按说明书年末年龄18–79岁演示符合合同的事故，取有效保额与2000万元较小者。")
        result["6"] = _cash_evidence(pid)
    else:
        result["5"] = _cash_evidence(pid)
    return result


def _dividend_evidence(pid, page, method):
    if pid in ADDITION:
        annual = _evidence("brochure", page, "当年度红利",
                           "参考案披露的当年新增保额；间隔内按流量插值并以相邻累积增额之差校正，再按目标累计保费与假设比例缩放。")
        cumulative = _evidence("terms", 4 if pid == CARING else 5, "增额红利方式指的是增加本合同的累积红利保险金额",
                               "上年累计增额+当年新增增额。")
        cash = _evidence("cash", 5 if pid == CARING else 6, "每1000元红利保险金额",
                         "保证利益现金价值+红利现金价值原格×累积增额÷1000。")
        if pid == CARING:
            return {
                "9": annual, "10": cumulative,
                "11": _evidence("terms", 4, "两者之和的500%给付特别生存金", "第5年给付5×(基本保额+累积增额)。"),
                "12": _evidence("terms", 4, "两者之和的100%给付生存保险金", "从第5年给付基本保额+累积增额。"),
                "13": _evidence("terms", 4, "以本合同约定的特别关爱金领取日零时本合同的基本保险金额和累积红利保险金额两者之和为基础",
                                "领取周年按 (基本保额+累积增额)×1000÷基本保额率×交费年期数。"),
                "14": _evidence("terms", 4, "基本保险金额和累积红利保险金额两者之和为基础",
                                "关爱金领取周年前以含红利的保额折算已交保费，与含红利现价值取大，领取后取含红利现价。"),
                "15": cash,
            }
        return {
            "7": annual, "8": cumulative,
            "9": _evidence("terms", 4, "以被保险人身故时本合同的基本保险金额和累积红利保险金额两者之和为基础",
                           "代入含红利年交保费、含红利现价及有效保额套用身故分支；有效保额=(基本保额+累积增额)×1.02^(年度−1)。"),
            "10": _evidence("terms", 5, "按被保险人身故时本合同的有效保险金额给付公共交通意外身故保险金",
                            "适龄事故下取含累积增额有效保额与2000万元较小者。"),
            "11": cash,
        }
    guaranteed_heading = "保证红利" if pid == PENSION else "保证利益"
    guaranteed_zero = _evidence("brochure", page, guaranteed_heading, "合同红利分配为非保证利益。")
    flow = _evidence("brochure", page, "年度红利" if pid == PENSION else "当年度红利",
                     "参考现金红利按本年累计保费的比率及假设百分比缩放，披露间隔按流量插值，末次披露后延用末期流量。")
    balance_formula = (
        "上年累计领取额加当年现金红利。"
        if method == "cash" else "上年累息余额×(1+假设利率)+本年现金红利；原条件原案可直取披露余额。"
    )
    balance = _evidence("brochure", page, "累积红利", balance_formula)
    columns = {PENSION: (7, 8, 9, 10), LIFE: (6, 8, 7, 9), BLESSING: (8, 10, 9, 11)}[pid]
    return dict(zip(map(str, columns), (guaranteed_zero, guaranteed_zero, flow, balance), strict=True))


def compute(pid, material_root, request):
    material_root = Path(material_root)
    rates = _rates(pid, material_root)
    key, premium, factor, method, interest, frequency = _check_request(pid, rates, request)
    _, age, pay, term = key
    rate = rates[key]
    basic = premium * rate.value / THOUSAND
    last_year = (105 if pid in {CARING, BLESSING} else 106) - age
    cash_table = _cash(pid, material_root)
    example = _example(pid, material_root)
    flows, implied_rates, flow_column, balance_column = _dividends(pid, material_root, last_year, request.get("baseline_rate"))
    identical = key == example.key and premium == example.premium and factor == 100 and frequency == "annual"
    headers = [list(column) for column in example.headers]
    if method == "cash":
        guaranteed_balance_column = 8 if pid == PENSION else balance_column - 1
        for column in (guaranteed_balance_column, balance_column):
            headers[column] = [
                "累计领取红利" if label == "累积红利" else label for label in headers[column]
            ]
    if pid == PENSION and frequency == "monthly":
        headers[4][-1] = "本年度养老年金（月领汇总）"

    nonguaranteed = {
        PENSION: [9, 10], CARING: list(range(9, 16)), TRAFFIC: list(range(7, 12)),
        LIFE: [7, 9], BLESSING: [9, 11],
    }[pid]
    evidence = {
        "0": _evidence("terms", 3, "保单年度", "投保当年为第1年。"),
        "1": _evidence("brochure", example.page, "年龄", "投保年龄+保单年度。"),
        "2": _evidence("brochure", example.page, "年度保险费", "交费期间内等额交费。"),
        "3": _evidence("brochure", example.page, "累计保险费", "每期保费×min(年度, 交费年期数)。"),
        **_guarantee_evidence(pid),
        **_dividend_evidence(pid, example.page, method),
    }
    notes = _notes(pid, method)
    if interest is not None:
        notes = [note for note in notes if not note.startswith("使用同版说明书连续年度")]
        notes.append(f"累息使用用户指定的年利率 {interest * 100}%。")
    if pid == PENSION and frequency == "monthly":
        notes.append("按月领取时首个给付年度计年末第一笔，后续完整年度计12笔。现金价值原件只核到年领，月领保证期内现价留缺。")

    rows, gaps, sources = [], {}, {}
    balance = red_total = ZERO
    for year in range(1, last_year + 1):
        age_end = age + year
        paid = premium * min(year, pay)
        in_year = premium if year <= pay else "-" if pid == PENSION else ZERO
        row = [year, age_end, in_year, paid]
        main_cell = cash_table.get(("main", key, year))
        cv = main_cell.value * premium / THOUSAND if main_cell else None
        main_gap = "同版现金价值原表在此组合及年度未列金额"
        if pid == PENSION:
            if age_end > 85:
                cv = ZERO
                if main_cell and main_cell.value != 0:
                    main_cell = None
            elif frequency == "monthly":
                cv = None
                main_cell = None
                main_gap = "现金价值表未明确按月领取的适用现价格"
        if pid == PENSION:
            row.extend((*_pension_benefits(age_end, int(term), frequency, basic, paid, cv), cv))
            cv_column = 6
        elif pid == CARING:
            row.extend(_caring_benefits(year, age, last_year, pay, basic, paid, cv))
            cv_column = 8
        elif pid == BLESSING:
            row.extend((
                basic if 5 <= year < last_year else ZERO,
                paid if year == last_year else ZERO,
                _strict_max(paid, cv),
                cv,
            ))
            cv_column = 7
        else:
            row.append(_life_death(basic, paid, cv, age_end - 1, year, pay))
            if pid == TRAFFIC:
                row.append(min(basic * GROWTH ** (year - 1), CAP_TRAFFIC) if 18 <= age_end < 80 else ZERO)
            cv_column = len(row)
            row.append(cv)
        _add_source(sources, year, cv_column, main_cell)
        for column in range(4, cv_column + 1):
            if row[column] is None:
                gaps[f"{year}:{column}"] = main_gap

        reference_paid = example.premium * min(year, example.key[2])
        flow = flows[year] * paid / reference_paid * factor / 100
        if year in example.rows:
            sources[f"{year}:{flow_column}"] = example.anchor(year, flow_column)

        if pid in ADDITION:
            red_total += flow
            total = basic + red_total
            price = cash_table.get(("added", key, year))
            added_cv = ZERO if not red_total else price.value * red_total / THOUSAND if price else None
            total_cv = None if None in (cv, added_cv) else cv + added_cv
            total_paid = total * THOUSAND / rate.value * min(year, pay)
            row.extend([flow, red_total])
            if pid == CARING:
                row.extend(_caring_benefits(year, age, last_year, pay, total, total_paid, total_cv))
                total_cv_column = 15
            else:
                row.extend((
                    _life_death(total, total_paid, total_cv, age_end - 1, year, pay),
                    min(total * GROWTH ** (year - 1), CAP_TRAFFIC) if 18 <= age_end < 80 else ZERO,
                    total_cv,
                ))
                total_cv_column = 11
            _add_source(sources, year, total_cv_column, price, related=main_cell)
            for column in range(flow_column + 2, total_cv_column + 1):
                if row[column] is None:
                    gaps[f"{year}:{column}"] = main_gap if cv is None else "同版红利保险金额现金价值原表在此组合及年度未列金额"
        else:
            if method == "cash":
                balance += flow
            elif identical and interest is None and year in example.rows:
                balance = Decimal(example.rows[year][1][balance_column])
                sources[f"{year}:{balance_column}"] = example.anchor(year, balance_column)
            elif balance == 0:
                balance = flow
            else:
                applicable_interest = interest if interest is not None else implied_rates.get(year)
                balance = None if applicable_interest is None or balance is None else balance * (1 + applicable_interest) + flow
            if pid == PENSION:
                row.extend([ZERO, ZERO, flow, balance])
            else:
                row.extend([ZERO, flow, ZERO, balance])
            if balance is None:
                gaps[f"{year}:{balance_column}"] = "未提供累息利率，且同版披露流量和余额无法确定到本年的累息假设"

        rows.append([_output_amount(value) for value in row])

    return {
        "implied_rates": implied_rates if method == "accumulate" and interest is None else {},
        "headers": headers,
        "rows": rows,
        "nonguaranteed": nonguaranteed,
        "notes": notes,
        "gaps": gaps,
        "evidence": evidence,
        "sources": sources,
        "basic_amount": float(basic),
        "basic_amount_source": rate.evidence("rate"),
    }
