"""Annual illustrations for the Taikang products in acceptance-20261212."""

from __future__ import annotations

import gzip
import json
from bisect import bisect_left
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple


ENDOWMENTS = {"510", "512"}
WHOLE_LIFE = {"511", "513"}
PENSION = "514"
PRODUCTS = ENDOWMENTS | WHOLE_LIFE | {PENSION}

SEX = {"男": "male", "女": "female"}
ZERO = Decimal(0)
HUNDRED = Decimal(100)
GROWTH = Decimal("1.02")
ILLUSTRATED_INTEREST = Decimal("0.02")


class Axis(NamedTuple):
    sex: str
    age: int
    pay: int
    term: str

    def year_count(self) -> int:
        return 105 - self.age if self.term in {"终身", "105"} else int(self.term)

    def paid_years(self, year: int) -> int:
        return min(self.pay, year)


class GridCell(NamedTuple):
    value: Decimal | None
    basis: Decimal
    page: int
    coordinate: str
    raw: str

    def scale(self, amount: Decimal) -> Decimal | None:
        return None if self.value is None else self.value * amount / self.basis

    def source(self, kind: str) -> dict:
        segment, row, column = map(int, self.coordinate.split(":"))
        return {
            "kind": kind,
            "page": self.page,
            "segment": segment,
            "row": row,
            "column": column,
            "index_base": 0,
            "raw": self.raw,
            "basis": int(self.basis),
        }


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _tsv_rows(path: Path):
    with gzip.open(path, "rt", encoding="utf-8") as file:
        for line in file:
            yield line.rstrip("\r\n").split("\t")


def _grid_cell(raw: str, basis: Decimal, page: str, coordinate: str) -> GridCell:
    value = None if raw in {"", "-", "#", "—"} else Decimal(raw.replace(",", ""))
    return GridCell(value, basis, int(page), coordinate, raw)


@lru_cache(maxsize=16)
def _rate_bases(root: Path, pid: str) -> dict[int, Decimal]:
    metadata = _read_json(root / "rate-revision" / pid / "rate.metadata.json")
    return {s["page"]: Decimal(s["basis"][0]) for s in metadata["segments"]}


@lru_cache(maxsize=16)
def _basic_rates(root: Path, pid: str) -> dict[Axis, GridCell]:
    rates = {}
    bases = _rate_bases(root, pid)
    path = root / "rate-revision" / pid / "rate.rows.tsv.gz"
    for kind, sex, age, pay, term, _, raw, page, _, _, coordinate in _tsv_rows(path):
        if kind == "basic" and raw not in {"", "-", "#", "—"}:
            axis = Axis(SEX[sex], int(age), int(pay), "105" if pid == PENSION else term)
            rates[axis] = _grid_cell(raw, bases[int(page)], page, coordinate)
    return rates


@lru_cache(maxsize=64)
def _cash_rates(root: Path, pid: str, axis: Axis) -> dict[tuple[str, int], GridCell]:
    directory = root / "candidates" / pid
    metadata = _read_json(directory / "cash.metadata.json")
    bases = {kind: Decimal(basis) for kind, basis in metadata["unit"].items()}
    grid = {}
    for kind, term, pay, age, sex, year, raw, page, coordinate in _tsv_rows(directory / "cash.rows.tsv.gz"):
        if term == axis.term and int(pay) == axis.pay and int(age) == axis.age and SEX[sex] == axis.sex:
            grid[kind, int(year)] = _grid_cell(raw, bases[kind], page, coordinate)
    return grid


@lru_cache(maxsize=64)
def _paidup_rates(root: Path, pid: str, axis: Axis) -> dict[int, GridCell]:
    bases = _rate_bases(root, pid)
    path = root / "rate-revision" / pid / "rate.rows.tsv.gz"
    rates = {}
    for kind, sex, age, pay, term, year, raw, page, _, _, coordinate in _tsv_rows(path):
        if kind == "paidup" and term == axis.term and int(pay) == axis.pay and int(age) == axis.age and SEX[sex] == axis.sex:
            rates[int(year)] = _grid_cell(raw, bases[int(page)], page, coordinate)
    return rates


class BrochureCell(NamedTuple):
    value: Decimal
    page: int
    row: int
    column: int
    table: str

    def source(self) -> dict:
        return {
            "kind": "brochure",
            "page": self.page,
            "row": self.row,
            "column": self.column,
            "index_base": 0,
            "table": self.table,
            "raw": str(self.value),
        }


class Reference(NamedTuple):
    axis: Axis
    premium: Decimal
    headers: tuple[str, ...]
    annual: dict[int, BrochureCell]
    balance: dict[int, BrochureCell]

    def matches(self, axis: Axis, premium: Decimal, factor: Decimal) -> bool:
        return axis == self.axis and premium == self.premium and factor == HUNDRED


@lru_cache(maxsize=16)
def _reference(root: Path, pid: str) -> Reference:
    blocks = _read_json(root / "candidates" / pid / "brochure.semantics.json")
    first = blocks[0]
    conditions = first["conditions"]
    pay = 1 if conditions["single_premium"] else int(conditions["pay_years"])
    term = "105" if pid == PENSION else conditions["term"].removesuffix("年")
    axis = Axis(SEX[conditions["sex"]], int(conditions["age"]), pay, term)
    annual = {}
    balance = {}
    headers = tuple(first["cols"])
    for block in blocks:
        if block["conditions"] != conditions or tuple(block["cols"]) != headers:
            raise ValueError("说明书演示续页条件或表头不一致")
        for index, row in enumerate(block["rows"]):
            year = int(row[0])
            for label, target in (
                ("当年度末红利/红利利益演示", annual),
                ("当年度末累积红利/红利利益演示", balance),
            ):
                if label in headers:
                    col = headers.index(label)
                    target[year] = BrochureCell(Decimal(row[col]), block["page"], index, col, block["table"])
    return Reference(axis, Decimal(conditions["first_row_premium_yuan"]), headers, annual, balance)


def _methods(pid: str) -> list[dict]:
    return [
        {"id": "cash", "label": "现金领取", "page": 3, "quote": "现金领取：您可以在保单红利派发日领取红利"},
        {"id": "accumulate", "label": "累积生息", "page": 3, "quote": "按我们每年确定的利率以年复利方式生息"},
        {"id": "offset", "label": "抵交保险费", "page": 4, "quote": "红利用于抵交下一期的应交保险费"},
        {"id": "paid_up", "label": "购买交清增额保险", "page": 4, "quote": "以红利作为一次交清的净保险费购买交清增额保险"},
    ] if pid in WHOLE_LIFE else [
        {"id": "cash", "label": "直接领取", "page": 3, "quote": "本产品红利实现方式包括直接领取、累积生息。"},
        {"id": "accumulate", "label": "累积生息", "page": 3, "quote": "本产品红利实现方式包括直接领取、累积生息。"},
    ]


def _check_product(pid: str) -> None:
    if pid not in PRODUCTS:
        raise ValueError(f"此适配仅支持泰康五款产品，收到 {pid}")


def spec(pid: str, material_root: Path) -> dict:
    _check_product(pid)
    root = Path(material_root)
    reference = _reference(root, pid)
    default = "cash" if pid in WHOLE_LIFE else "accumulate"
    notes = [
        "保证利益按正常有效保单演示，交费足额，未减保；身故或全残按正常责任毛额演示。",
        "原件只披露一个红利案例。换年龄、性别、交费期或保险期间所得红利按参考情景估算。",
    ]
    if pid in WHOLE_LIFE:
        notes += [
            "终身寿险表格演示至105周岁；保单保险期间为终身。0周岁投保须出生满30日。",
            "抵交适用于分期交费，期满转累积生息。未给累息利率时有余额的后续计息结果留缺。",
            "交清增额部分参与红利分配，同版无该部分的贡献度参数。",
        ]
    else:
        notes.append("累积生息演示默认使用说明书的年利率2%。")
    return {
        "examples": [dict(reference.axis._asdict(), premium=int(reference.premium), method=default, factor=100, interest=None)],
        "axes": [axis._asdict() for axis in sorted(_basic_rates(root, pid))],
        "distribution": "现金红利",
        "methods": _methods(pid),
        "default": default,
        "default_source": "contract" if pid in ENDOWMENTS else "illustration",
        "notes": notes,
    }


def _decimal(value, label: str, low: Decimal, high: Decimal | None = None) -> Decimal:
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{label}须为数字") from exc
    if not amount.is_finite() or not (low <= amount and (high is None or amount <= high)):
        raise ValueError(f"{label}超出范围")
    return amount


def _integer(value, label: str) -> int:
    amount = _decimal(value, label, ZERO)
    if amount != amount.to_integral_value():
        raise ValueError(f"{label}须为整数")
    return int(amount)


def _request(pid: str, request: dict, rates: dict[Axis, GridCell]):
    try:
        axis = Axis(request["sex"], _integer(request["age"], "投保年龄"), _integer(request["pay"], "交费年数"), request["term"])
        premium = _decimal(request["premium"], "每期保费", ZERO)
    except KeyError as exc:
        raise ValueError(f"缺演示输入 {exc.args[0]}") from exc
    if not isinstance(axis.sex, str) or not isinstance(axis.term, str) or axis not in rates:
        raise ValueError("投保年龄、性别、交费期和保险期间组合无有效基本保险金额费率")
    if premium == ZERO:
        raise ValueError("每期保费须大于零")
    if "example" in request and _integer(request["example"], "说明书案例编号") != 0:
        raise ValueError("本产品只有一个说明书演示案例")
    default = "cash" if pid in WHOLE_LIFE else "accumulate"
    method = request.get("method", default)
    if not isinstance(method, str) or method not in {option["id"] for option in _methods(pid)}:
        raise ValueError("无此红利领取方式")
    if method == "offset" and axis.pay == 1:
        raise ValueError("趸交无后续应交保费，不能选择抵交保险费")
    factor = _decimal(request.get("factor", 100), "红利假设百分数", ZERO, HUNDRED * 2)
    interest = request.get("interest")
    if interest is not None:
        if method not in {"accumulate", "offset"}:
            raise ValueError("只有累积生息和抵交方式接受红利累积年利率")
        interest = _decimal(interest, "红利累积年利率", ZERO, Decimal(1))
    elif pid not in WHOLE_LIFE and method == "accumulate":
        interest = ILLUSTRATED_INTEREST
    return axis, premium, method, factor, interest


@dataclass(frozen=True)
class Column:
    key: str
    header: tuple[str, ...]
    evidence: dict
    nonguaranteed: bool = False


def _proof(kind, page, quote, formula):
    return {"kind": kind, "page": page, "quote": quote, "formula": formula}


def _columns(pid: str, ref: Reference, method: str) -> list[Column]:
    columns: list[Column] = []

    def add(key, header, proof, nonguaranteed=False):
        label = ref.headers[header] if isinstance(header, int) else header
        columns.append(Column(key, tuple(label.split("/")), proof, nonguaranteed))

    reference_page = next(iter(ref.annual.values())).page
    add("year", 0, _proof("brochure", reference_page, "保单年度", "连续编号，从1起。"))
    add("age", 1, _proof("brochure", reference_page, "被保险人年度末年龄", "投保年龄＋保单年度。"))
    add("premium", 2, _proof("brochure", reference_page, "当年度保险费", "交费期内为约定每期保费，期满后为0。"))
    add("paid", 3, _proof("brochure", reference_page, "累计保险费", "每期保费×已到期且足额交纳的期数，抵交不减少累计已交。"))
    add("dividend_zero", 4, _proof("brochure", reference_page, "保证利益演示", "当年度末红利的保证利益演示取0。"))
    add("dividend", 5, _proof("brochure", reference_page, "红利利益演示", "当年度末红利取原案例年度流量；其余年度或条件按参考流量×当年累计保费比×红利假设估算。"), True)

    if method == "accumulate" and pid in WHOLE_LIFE:
        add("balance", "当年度末累积红利", _proof("brochure", 3, "红利留存在本公司，按我们每年确定的利率以年复利方式生息", "上年末累计红利×(1＋累积年利率)＋本年红利。"), True)

    if pid in WHOLE_LIFE:
        add("effective", 6, _proof("terms", 3, "第2个及以后各保单年度的有效保险金额为上一保单年度有效保险金额的1.02倍", "基本保险金额×1.02^(保单年度－1)。"))
        add("death", 7, _proof("terms", 4, "身故或者全残保险金", "年龄18周岁前取已交保费与现价较大值；其后取已交保费×到达年龄比例与现价较大值，交费期满后再与有效保险金额取最大值。"))
        add("cash_value", 8, _proof("cash", 1, "单位：10000元年交保险费", "每期保费×同条件年度现金价值表值÷10000。"))
        add("surrender", 9, _proof("brochure", reference_page, "当年度末退保金为当年度末现金价值", "取保证现金价值。"))
    else:
        if method == "accumulate":
            add("balance_zero", 6, _proof("brochure", reference_page, "保证利益演示", "当年度末累积红利的保证利益演示取0。"))
            interest_quote = "红利累积利率假设为年利率2.0%" if pid == PENSION else "红利累积利率假设为年利率2%"
            add("balance", 7, _proof("brochure", 4, interest_quote, "同条件披露值，否则上年末累计红利按利率结转，再加本年红利。"), True)
        if pid in ENDOWMENTS:
            add("death", 8, _proof("terms", 3, "身故保险金的数额为", "到达年龄0至17岁取已交保费与现价较大值，18至40岁、41至60岁及61岁以上依次为已交保费乘160%、140%、120%。"))
            add("survival", 9, _proof("terms", 3, "保险期间届满时仍然生存，我们按本合同的基本保险金额", "满期给付基本保险金额，其余年度为0。"))
            add("cash_value", 10, _proof("cash", 1, "现金价值全表（不含年度末生存给付）", "趸交保费×同条件年度现金价值表值÷1000。"))
            add("surrender", 11, _proof("brochure", 4, "当年度末退保金为当年度末现金价值（不含当年度末生存给付）加当年度末生存给付", "保证现金价值加当年度末生存给付。"))
        else:
            add("survival", 8, _proof("terms", 4, "至首个养老保险金领取日（不含该日）前", "59岁及以下投保在第6保单年度初起、首领前按基本保额给付生存金。首领及后续约定周年日按基本保额给付养老金，保单年度末一并展示。"))
            add("remaining_pension", 9, _proof("terms", 4, "养老保险金总额扣除累计已给付的养老保险金后的余额", "保证期内取尚未支付的保证养老金，按年末身故时点；期外为0。"))
            add("death", 10, _proof("terms", 4, "您累计已交纳的本合同的保险费（不计息）", "首领前取累计已交保费，首领后取0。"))
            add("cash_value", 11, _proof("cash", 1, "现金价值全表（不含年度末生存给付）", "每期保费×同条件年度现金价值表值÷1000。"))
            add("surrender", 12, _proof("brochure", 4, "保证给付期内最后一个保单年度及之后，当年度末退保金为当年度末现金价值", "在保证期最后一个演示年度前，为当年度末现价加生存给付；自该年度起为当年度末现价。"))

    if method == "offset":
        add("offset", "当年度抵交保费", _proof("brochure", 4, "红利用于抵交下一期的应交保险费", "交费期内取上年末留存红利与当期应交保费的较小值，首期为0。"), True)
        add("net_premium", "当年度实付保险费", _proof("brochure", 4, "抵交下一期的应交保险费", "当期应交保费减当期抵交。"), True)
        add("balance", "当年度末抵交留存或累息余额", _proof("brochure", 4, "抵交保险费方式自动变更为累积生息方式", "交费期内为上年留存减抵交再加本年红利，留存不计息；期满后按复利累积红利。"), True)
    if method == "paid_up":
        add("new_basic", "交清增额/当年度新增基本保险金额", _proof("rate", 5 if pid == "511" else 4, "以10000元交清增额基本保险金额为计算单位", "现金红利参考情景金额÷(净费率原值÷10000)。"), True)
        add("added_basic", "交清增额/累积基本保险金额", _proof("terms", 5, "增加本合同的累积交清增额基本保险金额", "累加各年新增交清增额基本保险金额。"), True)
        add("added_effective", "交清增额/累积有效保险金额", _proof("terms", 5, "累积交清增额有效保险金额", "累积交清增额基本保险金额×1.02^(保单年度－1)。"), True)
        add("added_cash", "交清增额/当年度末现金价值", _proof("cash", 5, "单位：10000元交清增额基本保险金额", "累积交清增额基本保险金额×同条件增额现价表值÷10000。"), True)
        add("added_death", "交清增额/当年度末身故或者全残给付", _proof("terms", 5, "交清增额保险的身故或者全残保险金", "成年且交费期满后在增额现金价值和增额有效保险金额中取较大值，其余期间取增额现价。"), True)
        add("total_cash", "含交清增额/当年度末退保金", _proof("brochure", 4, "可能还包括由于红利分配而产生的相关利益", "保证退保金加交清增额现金价值。"), True)
        add("total_death", "含交清增额/当年度末身故或者全残给付", _proof("terms", 5, "购买交清增额保险后，交清增额保险的身故或者全残保险金如下", "保证身故或者全残给付加交清增额给付。"), True)
    return columns


def _death_factor(attained_age: int) -> Decimal:
    if attained_age < 18:
        return Decimal(1)
    if attained_age <= 40:
        return Decimal("1.6")
    if attained_age <= 60:
        return Decimal("1.4")
    return Decimal("1.2")


def _pension_benefits(axis: Axis, year: int, paid: Decimal, basic: Decimal, cash: Decimal | None):
    if axis.age >= 65:
        # The cooling-off payment falls in year one, before the first anniversary.
        # The cash table has the final guaranteed payment in the 24th illustration row.
        survival = basic
        final_guarantee = 24
        remaining = basic * max(0, final_guarantee - year + 1)
        death = ZERO
    else:
        first = 65 - axis.age
        final_guarantee = first + 24
        survival = basic if year >= first or (axis.age <= 59 and year >= 5) else ZERO
        # The illustrated survival payment is at the start of the next year.
        # The annual death snapshot is immediately before that moment.
        remaining = basic * (final_guarantee - year + 1) if first < year <= final_guarantee else ZERO
        death = paid if year <= first else ZERO
    surrender = None if cash is None else cash + (survival if year < final_guarantee else ZERO)
    return {"survival": survival, "remaining_pension": remaining, "death": death, "surrender": surrender}


def _benefits(pid: str, axis: Axis, year: int, paid: Decimal, basic: Decimal, cash: Decimal | None):
    attained_age = axis.age + year - 1
    premium_benefit = paid * _death_factor(attained_age)
    if pid in ENDOWMENTS:
        if attained_age < 18:
            death = None if cash is None else max(paid, cash)
        else:
            death = premium_benefit
        survival = basic if year == int(axis.term) else ZERO
        surrender = None if cash is None else cash + survival
        return {"death": death, "survival": survival, "surrender": surrender}
    if pid == PENSION:
        return _pension_benefits(axis, year, paid, basic, cash)
    effective = basic * GROWTH ** (year - 1)
    death = None if cash is None else max(premium_benefit, cash)
    if death is not None and attained_age >= 18 and year > axis.pay:
        death = max(death, effective)
    return {"effective": effective, "death": death, "surrender": cash}


def _projected_dividend(ref: Reference, anchors: list[int], axis: Axis, premium: Decimal, year: int, factor: Decimal):
    if factor == ZERO:
        return ZERO, None
    exact = ref.annual.get(year)
    if exact is not None:
        amount = exact.value
    else:
        index = bisect_left(anchors, year)
        if index == len(anchors):
            amount = ref.annual[anchors[-1]].value
        elif index == 0:
            raise ValueError("说明书缺首年度红利，不能建立红利参考曲线")
        else:
            left, right = anchors[index - 1], anchors[index]
            start, end = ref.annual[left].value, ref.annual[right].value
            fraction = Decimal(year - left) / Decimal(right - left)
            amount = start * (end / start) ** fraction if start > ZERO and end > ZERO else start + (end - start) * fraction
    target_paid = premium * axis.paid_years(year)
    reference_paid = ref.premium * ref.axis.paid_years(year)
    result = amount * target_paid / reference_paid * factor / HUNDRED
    return result, None if exact is None else exact.source()


def _compound(previous: Decimal | None, flow: Decimal, interest: Decimal | None):
    if previous == ZERO:
        return flow
    if previous is None or interest is None:
        return None
    return previous * (1 + interest) + flow


def _money(value):
    return None if value is None else int(value.to_integral_value(rounding=ROUND_HALF_UP))


def _sum(left, right):
    return None if left is None or right is None else left + right


def _notes(pid: str, axis: Axis, basic: Decimal, method: str, exact: bool, interest):
    notes = [
        "金额按说明书精度四舍五入至元。年度内均正常有效、应交保费足额、未减保。身故给付为未扣限额的年度末正常责任毛额。",
        "红利非保证。非披露年度在相邻正红利间等比插值，零端点线性插值，末次披露后沿用末年红利。按当年度累计已交保费相对参考比例及红利假设缩放。",
    ]
    if exact:
        notes.append("同条件、同保费、100%时，年度红利披露年份保留说明书数字。有同利率累息披露值时保留其余额；跳年按上一可用余额及本年度的估算红利递推。")
    if pid in WHOLE_LIFE:
        notes.append("终身合同的年度表演示至105周岁。到达年龄按投保年龄＋保单年度－1；该年龄用于身故及全残计价。")
    if pid == PENSION:
        notes.append("生存给付依说明书注4将下一年度初合并至本年度末，身故取年度末、当次生存给付前。")
        if axis.age >= 65:
            notes.append(f"第1保单年度内，另于犹豫期结束次日给付首笔养老保险金 {_money(basic)} 元。保证期最后一笔给付采用同版现价第24年度归零的口径。")
    if method in {"accumulate", "offset"}:
        if interest is None:
            notes.append("同版说明书没有给出累积年利率。留存为正时需要输入利率，相关累积余额留缺。")
        else:
            notes.append(f"按 {interest * HUNDRED:g}% 年利率演示累积生息。")
    if method == "offset":
        notes.append("红利先抵下一期应交保费，交费期内留存不计息，期满后留存转为累积生息。")
    if method == "paid_up":
        notes.append("本表按现金红利参考情景估算交清增额。原件说明交清增额部分参与红利分配，同版资料没有独立贡献度，表内交清增额及合计均未计该部分的再分红。")
    return notes


def compute(pid: str, material_root: Path, request: dict) -> dict:
    with localcontext() as context:
        context.prec = 48
        return _compute(pid, Path(material_root), request)


def _compute(pid: str, root: Path, request: dict) -> dict:
    _check_product(pid)
    rates = _basic_rates(root, pid)
    axis, premium, method, factor, interest = _request(pid, request, rates)
    reference = _reference(root, pid)
    exact = reference.matches(axis, premium, factor)
    anchors = sorted(reference.annual)
    columns = _columns(pid, reference, method)
    basic_cell = rates[axis]
    basic = basic_cell.scale(premium)
    cash_rates = _cash_rates(root, pid, axis)
    paidup_rates = _paidup_rates(root, pid, axis) if method == "paid_up" else {}
    rows, sources, gaps = [], {}, {}
    previous = ZERO
    cumulative_basic = ZERO

    for year in range(1, axis.year_count() + 1):
        billed = premium if year <= axis.pay else ZERO
        paid = premium * axis.paid_years(year)
        cash_cell = cash_rates.get(("main", year))
        cash = None if cash_cell is None else cash_cell.scale(premium)
        flow, flow_source = _projected_dividend(reference, anchors, axis, premium, year, factor)
        values = {"year": year, "age": axis.age + year, "premium": billed, "paid": paid, "dividend_zero": ZERO, "dividend": flow, "cash_value": cash}
        row_sources = {"dividend": flow_source, "cash_value": None if cash_cell is None else cash_cell.source("cash")}
        row_gaps = {}
        if cash is None:
            reason = "同版现金价值表缺该条件和保单年度的基础现价"
            row_gaps.update(cash_value=reason, surrender=reason, death=reason)
        values.update(_benefits(pid, axis, year, paid, basic, cash))

        if method == "accumulate":
            anchor = reference.balance.get(year) if exact and interest == ILLUSTRATED_INTEREST else None
            previous = anchor.value if anchor is not None else _compound(previous, flow, interest)
            values.update(balance=previous, balance_zero=ZERO)
            if anchor is not None:
                row_sources["balance"] = anchor.source()
            if previous is None:
                row_gaps["balance"] = "同版无累息演示利率，需要输入累积年利率"
        elif method == "offset":
            used = min(previous, billed) if year <= axis.pay else ZERO
            previous = previous - used + flow if year <= axis.pay else _compound(previous, flow, interest)
            values.update(offset=used, net_premium=billed - used, balance=previous)
            if previous is None:
                row_gaps["balance"] = "抵交已结束，同版无转入累积生息后的演示利率，需要输入累积年利率"
        elif method == "paid_up":
            net = paidup_rates.get(year)
            if flow == ZERO:
                new_basic = ZERO
            elif net is None or net.value is None or net.value <= ZERO:
                new_basic = None
                row_gaps["new_basic"] = "同版交清增额费率表缺本条件本年度的正净费率"
            else:
                new_basic = flow * net.basis / net.value
                row_sources["new_basic"] = net.source("rate")
            cumulative_basic = _sum(cumulative_basic, new_basic)
            added_effective = None if cumulative_basic is None else cumulative_basic * GROWTH ** (year - 1)
            added_cell = cash_rates.get(("added", year))
            if cumulative_basic == ZERO:
                added_cash = ZERO
            elif added_cell is None or added_cell.value is None:
                added_cash = None
                row_gaps["added_cash"] = "同版交清增额现金价值表缺本条件本年度的增额现价值"
            elif cumulative_basic is None:
                added_cash = None
            else:
                added_cash = added_cell.scale(cumulative_basic)
                row_sources["added_cash"] = added_cell.source("cash")
            if cumulative_basic is None:
                reason = "至少一期交清增额净费率缺失，无法确定累积增额"
                for key in ("added_basic", "added_effective", "added_cash", "added_death", "total_cash", "total_death"):
                    row_gaps.setdefault(key, reason)
            added_death = added_cash
            if added_cash is not None and axis.age + year - 1 >= 18 and year > axis.pay:
                added_death = max(added_cash, added_effective)
            values.update(
                new_basic=new_basic,
                added_basic=cumulative_basic,
                added_effective=added_effective,
                added_cash=added_cash,
                added_death=added_death,
                total_cash=_sum(cash, added_cash),
                total_death=_sum(values["death"], added_death),
            )
            if added_cash is None:
                for key in ("added_death", "total_cash", "total_death"):
                    row_gaps.setdefault(key, row_gaps["added_cash"])
            if cash is None:
                row_gaps.setdefault("total_cash", row_gaps["cash_value"])
                row_gaps.setdefault("total_death", row_gaps["death"])

        row = []
        for index, col in enumerate(columns):
            value = values[col.key]
            row.append(value if col.key in {"year", "age"} else _money(value))
            if value is None:
                gaps[f"{year}:{index}"] = row_gaps[col.key]
            if row_sources.get(col.key) is not None:
                sources[f"{year}:{index}"] = row_sources[col.key]
        rows.append(row)

    return {
        "headers": [list(col.header) for col in columns],
        "rows": rows,
        "nonguaranteed": [index for index, col in enumerate(columns) if col.nonguaranteed],
        "notes": _notes(pid, axis, basic, method, exact, interest),
        "gaps": gaps,
        "evidence": {str(index): col.evidence for index, col in enumerate(columns)},
        "sources": sources,
        "basic_amount": _money(basic),
        "basic_amount_source": basic_cell.source("rate"),
    }
