"""Ordinary annual illustrations for eleven products in acceptance-20261212."""

from __future__ import annotations

import gzip
import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple


BAINIAN = {"529", "530"}
RUIZHONG = {"532", "533", "534", "535", "536", "537"}
ENDOWMENTS = {"535", "536"}
FREQUENCY_PRODUCTS = {"532", "548", "549", "555"}
PRODUCTS = BAINIAN | RUIZHONG | {"548", "549", "555"}
SEXES = {"男": "male", "女": "female"}
PLANS = {"计划一": "85", "计划二": "90", "计划三": "终身"}
FIRST = "first"
ZERO = Decimal(0)
GROWTH = Decimal("1.025")
EMPTY = {"", "-", "—", "#"}


class Axis(NamedTuple):
    sex: str
    age: int
    pay: int
    term: str


class Cell(NamedTuple):
    value: Decimal
    basis: Decimal
    page: int
    coordinate: str
    raw: str

    def apply(self, amount: Decimal) -> Decimal:
        return self.value * amount / self.basis

    def source(self, kind: str) -> dict:
        segment, row, column = map(int, self.coordinate.split(":"))
        return {
            "kind": kind, "page": self.page, "segment": segment, "row": row,
            "column": column, "index_base": 0, "raw": self.raw, "basis": int(self.basis),
        }


class Reference(NamedTuple):
    axis: Axis
    premium: int
    frequency: str | None
    page: int
    headers: tuple[str, ...]


@dataclass
class Annual:
    axis: Axis
    year: int
    years: int
    premium: Decimal
    basic: Decimal
    cash: Decimal | None
    pension: Decimal = ZERO
    pension_before: Decimal = ZERO

    @property
    def billed(self) -> Decimal:
        return self.premium if self.year <= self.axis.pay else ZERO

    @property
    def paid(self) -> Decimal:
        return self.premium * min(self.year, self.axis.pay)

    @property
    def attained(self) -> int:
        return self.axis.age + self.year - 1

    @property
    def final(self) -> bool:
        return self.year == self.years


def _json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _grid(path: Path):
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        for line in stream:
            yield line.rstrip("\r\n").split("\t")


def _cell(raw, basis, page, coordinate):
    return Cell(Decimal(raw.replace(",", "")), basis, int(page), coordinate, raw)


def _require_product(pid: str) -> None:
    if pid not in PRODUCTS:
        raise ValueError(f"未登记非分红产品 {pid}")


def _rate_term(pid, raw):
    if pid == "532" and raw.startswith("合同生效后的"):
        return FIRST
    if pid == "548" and raw.startswith("至") and raw.endswith("周岁"):
        return raw[1:-2]
    if pid in ENDOWMENTS:
        return "6"
    return "终身" if raw == "-" else raw


@lru_cache(maxsize=16)
def _rates(root: Path, pid: str) -> dict[Axis, Cell]:
    folder = root / "rate-revision" / pid
    meta = _json(folder / "rate.metadata.json")
    bases = {int(segment["page"]): Decimal(segment["basis"][0]) for segment in meta["segments"]}
    result = {}
    for kind, sex, age, pay, term, _, raw, page, _, _, coordinate in _grid(folder / "rate.rows.tsv.gz"):
        if kind != "basic" or raw in EMPTY:
            continue
        cell = _cell(raw, bases[int(page)], page, coordinate)
        if cell.value <= ZERO:
            continue
        axis = Axis(SEXES[sex], int(age), int(pay), _rate_term(pid, term))
        if axis in result:
            raise ValueError(f"{pid} 基础费率条件重复 {axis}")
        result[axis] = cell
    return result


@lru_cache(maxsize=2)
def _cash(root: Path, pid: str) -> dict[Axis, dict[int, Cell]]:
    folder = root / "candidates" / pid
    meta = _json(folder / "cash.metadata.json")
    # The RuiZhong PDFs omit this basis. It is applied only after checking the
    # requested condition belongs to a table covered by a matched brochure case.
    raw_basis = meta["unit"]["main"]
    if raw_basis is None and pid in RUIZHONG:
        raw_basis = 1000
    if raw_basis is None:
        raise ValueError(f"{pid} 现价缺计价基数")
    basis = Decimal(raw_basis)
    result: dict[Axis, dict[int, Cell]] = {}
    for kind, term, pay, age, sex, year, raw, page, coordinate in _grid(folder / "cash.rows.tsv.gz"):
        if raw in EMPTY:
            continue
        if pid == "548" and PLANS.get(kind) != term:
            raise ValueError("保障计划和现价期限不一致")
        if pid == "532" and term == "首个保单周年日起领":
            term = FIRST
        axis = Axis(SEXES[sex], int(age), int(pay), term)
        selected = result.setdefault(axis, {})
        year = int(year)
        if year in selected:
            raise ValueError(f"{pid} 现价条件和年度重复 {axis} 第{year}年")
        selected[year] = _cell(raw, basis, page, coordinate)
    return result


def _reference_axis(pid, conditions):
    pay = 1 if conditions["single_premium"] else int(conditions["pay_years"])
    if pid == "532":
        term = conditions["pension_start_age"]
    elif pid == "548":
        term = PLANS[conditions["plan"]]
    else:
        term = conditions.get("term", "终身").removesuffix("年")
    return Axis(SEXES[conditions["sex"]], int(conditions["age"]), pay, term)


@lru_cache(maxsize=16)
def _references(root, pid):
    raw = _json(root / "candidates" / pid / "brochure.semantics.json")
    result = {}
    for block in raw:
        conditions = block["conditions"]
        axis = _reference_axis(pid, conditions)
        reference = Reference(
            axis, int(conditions["first_row_premium_yuan"]),
            "annual" if pid in FREQUENCY_PRODUCTS else None, block["page"], tuple(block["cols"]),
        )
        if axis in result:
            if result[axis].headers != reference.headers or result[axis].premium != reference.premium:
                raise ValueError(f"{pid} 说明书续表条件不一致")
        else:
            result[axis] = reference
    return tuple(result.values())


def _term_config(pid, term):
    if pid == "532":
        label = "首个保单周年日起领" if term == FIRST else f"{term}周岁后首个保单周年日起领"
        return {"kind": "whole_life", "label": label}
    if pid == "548":
        if term == "终身":
            return {"kind": "whole_life", "label": "计划三 · 终身"}
        label = "计划一" if term == "85" else "计划二"
        return {"kind": "to_age", "age": int(term), "label": f"{label} · 至{term}周岁后首个保单周年日"}
    if term == "终身":
        return {"kind": "whole_life"}
    return {"kind": "fixed", "years": int(term)}


def _table_notes(pid: str) -> list[str]:
    notes = [
        "正常有效保单按足额交费、未减保、无贷款欠款演示。金额按说明书列精度取整，身故或全残列为正常责任毛额。",
    ]
    if pid not in ENDOWMENTS | {"533", "548"}:
        notes.append("保险期间为终身，表格按同版说明书的年度范围展示至105周岁。")
    if pid in RUIZHONG:
        notes.append("原现金价值表未印计价基数。用同版说明书原案逐年核对，只在与原案性别、交费期及保障或起领条件相同的连续表段采用每千元当期保费比例。其余表段的正值未定标。")
    if pid in BAINIAN:
        notes.append("按说明书约定基本保险金额的整元精度取计价保额。现金表以每千元基本保险金额为分母，说明书提示存在舍入差。")
    if pid in {"532", "533", "537", "555"}:
        notes.append("原案身故或全残比较现金价值时使用给付前口径，年末现价为给付后口径。按同年度当次年金加回现金价值，已领年金口径仅扣除当次前的金额。")
    if pid == "532":
        notes.append("合同默认月领，参考案例为年领。首个周年日起领的20个费率条件在对应现价表缺行，相关金额留缺。")
    if pid == "533":
        notes.append("满期行的现价在满期给付后归零，缺同一时点给付前可用于身故或全残比较的现价。原案该格可显示说明书披露值。")
    if pid == "548":
        notes.append("说明书共三个保障计划案例，计划三分两页；计划三于90岁后首个保单周年日起现价为零。演示口径在对应周年日之前的当年度末保留现金值，从下一保单年度起归零。")
    if pid in {"548", "549"}:
        notes.append("投保时已到起领年龄的情形按签收日与生效日同日演示，自犹豫期结束后的首个符合所选频率的周年日或周月日给付。")
    if pid in FREQUENCY_PRODUCTS:
        notes.append("同版现金表按披露年领情景绑定，未见单列月领现价。月领给付按各保单年度内应领期数加总，现金价值及依赖它的身故给付按格标记缺因。")
    return notes


def spec(pid: str, material_root: Path) -> dict:
    _require_product(pid)
    root = Path(material_root)
    axes = sorted(_rates(root, pid))
    examples = []
    for case in _references(root, pid):
        display = dict(case.axis._asdict(), premium=case.premium)
        if case.frequency is not None:
            display["frequency"] = case.frequency
        examples.append(display)
    result = {
        "axes": [axis._asdict() for axis in axes],
        "examples": examples,
        "terms": {term: _term_config(pid, term) for term in sorted({axis.term for axis in axes})},
        "notes": _table_notes(pid),
    }
    if pid in FREQUENCY_PRODUCTS:
        result["frequencies"] = ["annual", "monthly"]
    if pid == "532":
        result["term_label"] = "养老年金起领"
        result["default_frequency"] = "monthly"
    elif pid == "548":
        result["term_label"] = "保障计划"
    return result


def _decimal(value, label):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{label}须为数字") from exc
    if not result.is_finite():
        raise ValueError(f"{label}须为有限数字")
    return result


def _integer(value, label):
    result = _decimal(value, label)
    if result < ZERO or result != result.to_integral_value():
        raise ValueError(f"{label}须为非负整数")
    return int(result)


def _parse_request(root, pid, request):
    rates = _rates(root, pid)
    try:
        axis = Axis(request["sex"], _integer(request["age"], "投保年龄"), _integer(request["pay"], "交费年数"), request["term"])
        premium = _decimal(request["premium"], "每期保费")
    except KeyError as exc:
        raise ValueError(f"缺少试算参数 {exc.args[0]}") from exc
    if not isinstance(axis.sex, str) or not isinstance(axis.term, str) or axis not in rates:
        raise ValueError("投保性别、年龄、交费期与期限或起领条件的组合无现行基本保险金额费率")
    if premium <= ZERO:
        raise ValueError("每期保费须大于零")
    frequency = request.get("frequency")
    if pid in FREQUENCY_PRODUCTS:
        if frequency is None:
            frequency = "monthly" if pid == "532" else "annual"
        if frequency not in ("annual", "monthly"):
            raise ValueError("养老金领取频率只接受 annual 或 monthly")
    elif frequency is not None:
        raise ValueError("此产品没有可选领取频率")
    return axis, premium, frequency, rates[axis]


def _year_count(pid, axis):
    if pid == "532" or axis.term == "终身":
        return 105 - axis.age
    if pid == "548":
        return int(axis.term) - axis.age
    return int(axis.term)


def _cash_basis_segments(root, pid, axis, grid):
    if pid not in RUIZHONG:
        return None
    return {
        cell.coordinate.split(":", 1)[0]
        for case in _references(root, pid)
        if (case.axis.sex, case.axis.pay, case.axis.term) == (axis.sex, axis.pay, axis.term)
        for cell in grid.get(case.axis, {}).values()
    }


def _cash_for(pid, frequency, axis, year, years, grid, scale, basis_segments):
    if pid == "548" and (
        (axis.term == "终身" and axis.age + year > 90)
        or (axis.term != "终身" and year == years)
    ):
        if frequency == "monthly":
            return ZERO, None, ""
    if frequency == "monthly":
        return None, None, "同版现金价值表仅可验证年领，缺月领条件下本年度的现金价值。"
    cell = grid.get(year)
    if cell is None:
        return None, None, "同版现金价值表缺该交费与保障或起领组合的本年度现价。"
    if basis_segments is not None and cell.coordinate.split(":", 1)[0] not in basis_segments and cell.value != ZERO:
        return None, None, "该表段未列计价单位，且无相同性别、交费与保障或起领条件的同版案例定标。"
    source = cell.source("cash")
    if basis_segments is not None:
        if cell.value == ZERO and cell.coordinate.split(":", 1)[0] not in basis_segments:
            source.pop("basis")
        else:
            source["basis_source"] = "同版说明书案例现金价值/现金表原格的比例，限同一已校核表段"
    return cell.apply(scale), source, ""


def _pension(pid: str, axis: Axis, year: int, years: int, basic: Decimal, frequency: str | None):
    if pid == "533":
        return basic if 5 <= year < years else ZERO
    if pid == "537":
        return basic if year >= 6 else ZERO
    if pid not in FREQUENCY_PRODUCTS:
        return ZERO

    if pid == "532":
        first_year = 1 if axis.term == FIRST else int(axis.term) - axis.age
        monthly_start = first_year * 12
        monthly_rate = Decimal("0.085")
    else:
        start_age = 70 if pid == "549" else (60 if axis.sex == "male" else 55)
        first_year = max(1, start_age - axis.age)
        from_first_month = pid in {"548", "549"} and axis.age >= start_age
        monthly_start = 1 if from_first_month else first_year * 12
        monthly_rate = Decimal("0.084" if pid == "555" else "0.0845")

    last_year = years - 1 if pid == "548" and axis.term != "终身" else years
    if frequency == "annual":
        if not first_year <= year <= last_year:
            return ZERO
        return basic * min(year, axis.pay) if pid == "555" else basic

    first_month = max(monthly_start, (year - 1) * 12 + 1)
    last_month = min(year * 12, years * 12 - (last_year < years))
    if pid == "555":
        paid_units = sum(min(month // 12, axis.pay) for month in range(first_month, last_month + 1))
    else:
        paid_units = max(0, last_month - first_month + 1)
    return basic * monthly_rate * paid_units


def _age_factor(age: int) -> Decimal:
    if age < 18:
        return Decimal(1)
    if age <= 40:
        return Decimal("1.6")
    if age <= 60:
        return Decimal("1.4")
    return Decimal("1.2")


def _max_cash(amount: Decimal, cash: Decimal | None, add_back: Decimal = ZERO):
    return None if cash is None else max(amount, cash + add_back)


def _benefits(pid: str, row: Annual):
    output = {"cash": row.cash}
    if pid in BAINIAN | {"534"}:
        effective = row.basic * GROWTH ** (row.year - 1)
        paid_benefit = row.paid * _age_factor(row.attained)
        # BaiNian ends payment at the anniversary after the final premium;
        # RuiZhong ends it the day after the final premium is due.
        post_pay = row.year > row.axis.pay if pid in BAINIAN else row.year >= row.axis.pay
        if row.attained >= 18 and post_pay:
            paid_benefit = max(paid_benefit, effective)
        output.update(effective=effective, death=_max_cash(paid_benefit, row.cash))
    elif pid in ENDOWMENTS:
        output.update(
            maturity=row.basic if row.final else ZERO,
            death=_max_cash(row.paid * _age_factor(row.attained), row.cash),
        )
    elif pid in {"532", "533"}:
        output.update(
            maturity=row.paid if pid == "533" and row.final else ZERO,
            death=_max_cash(row.paid - row.pension_before, row.cash, row.pension),
            pension="-" if pid == "532" and row.pension == ZERO else row.pension,
        )
        if pid == "533" and row.final:
            output["death"] = None
    elif pid in {"537", "555"}:
        output.update(
            death=_max_cash(row.paid, row.cash, row.pension),
            pension="-" if pid == "537" and row.pension == ZERO else row.pension,
        )
    elif pid == "548":
        remaining = max(ZERO, row.paid - row.pension_before - row.pension)
        if row.axis.term == "终身" and row.attained >= 90:
            death = remaining
        else:
            death = _max_cash(remaining, row.cash)
        output.update(maturity=row.basic if row.axis.term != "终身" and row.final else ZERO, pension=row.pension, death=death)
    else:
        output.update(pension=row.pension, death=_max_cash(row.paid, row.cash))
    return output


def _proof(kind, page, quote, formula):
    return {"kind": kind, "page": page, "quote": quote, "formula": formula}


def _pension_proof(pid, frequency):
    if pid == "532":
        return _proof("terms", 3, "8.5%给付一次养老年金" if frequency == "monthly" else "按本合同基本保险金额给付一次养老年金", "按所选起领日，自达到时点起每个合格周年日支付基本保额，或每个合格周月日支付基本保额的8.5%。")
    if pid == "533":
        return _proof("terms", 2, "自本合同第5个保单周年日起", "第5周年日至满期日前，每个周年日支付基本保额。")
    if pid == "537":
        return _proof("terms", 2, "自本合同第六个保单周年日起", "第6周年日起，每个周年日支付基本保额。")
    if pid in {"548", "549"}:
        return _proof("terms", 4 if pid == "548" else 3, "按本合同基本保险金额的8.45%给付养老保险金" if frequency == "monthly" else "按本合同基本保险金额给付养老保险金", "领取起始日后按周年日支付基本保额，或每个周月日支付基本保额的8.45%。有限期计划排除满期当日。")
    return _proof("terms", 4, "我们按年领金额的8.4%给付" if frequency == "monthly" else "基本保险金额与已经过完整保单年度数", "支付当日取已完整度过的保单年度数与交费年数的较小者，乘基本保额。月领再乘8.4%，汇总当年各期。")


def _death_proof(pid):
    if pid in BAINIAN:
        return _proof("terms", 3, "累计已交保险费的一定比例与被保险人身故或全残时的到达年龄", "18岁前取已交保费与现价较高者；18岁起用到达年龄比例乘已交保费与现价比较，交费期满后还与年度保险金额比较。")
    if pid == "534":
        return _proof("terms", 2, "到达年龄所对应的给付比例", "成年后将已交保费按到达年龄比例与同年现价取最大，交费期满日起还比较基本保额×1.025^(年度－1)；未成年时取已交保费和现价的较高者。")
    if pid in ENDOWMENTS:
        return _proof("terms", 3, "被保险人身故时本合同的现金价值", "取已交保费按到达年龄乘100%、160%、140%或120%和现价二者中的较高者。")
    if pid in {"532", "533"}:
        quote = "已交保险费减去累计已领取的养老年金" if pid == "532" else "已交保险费减去累计已领取的年金"
        return _proof("terms", 3 if pid == "532" else 2, quote, "按给付前口径，取累计保费减此前已领年金、年末现价加当次年末给付中的较高者。")
    if pid == "548":
        return _proof("terms", 4, "本合同累计已交保险费扣除累计已给付", "取累计保费扣累计领取养老保险金后的余额和年末现价的较高者；计划三过90周岁对应周年日后仅取余额，最低为0。")
    if pid == "549":
        return _proof("terms", 3, "本合同累计已交保险费与本合同现金价值", "累计已交保费与给付后现金价值的较高者。")
    if pid == "555":
        return _proof("terms", 4, "本合同累计已交保险费", "取累计已交保费和年末现价加当次年末给付中的较高者。")
    return _proof("terms", 2, "本合同的已交保险费", "取累计已交保费和年末现价加当次年末给付中的较高者。")


def _cash_proof(pid):
    if pid in BAINIAN:
        return _proof("cash", 1, "每1,000元基本保险金额", "同年现价原表值乘约定基本保险金额，除以1000。")
    if pid in RUIZHONG:
        return _proof("cash", 1, "求和项:现金价值", "同年现价表值乘每期保费，除以1000。计价比例由同版说明书的可对齐案例验证。")
    if pid in {"548", "549"}:
        return _proof("cash", 1, "年末现金价值", "同计划、保障、性别、年龄和交费期间的同年原表现价乘每期保费，除以1000。")
    return _proof("cash", 1, "每1000元保费", "同年现金价值原格乘每期保费，除以1000。")


def _maturity_proof(pid):
    if pid == "533":
        return _proof("terms", 2, "我们将按本合同已交保险费", "满期时支付累计已交保险费。")
    if pid == "548":
        return _proof("terms", 4, "按本合同基本保险金额给付满期保险金", "计划一或二在对应年龄满期时支付基本保额。")
    return _proof("terms", 2, "本合同载明的基本保险金额", "六年保险期间届满时支付基本保额。")


def _layout(root, pid, term, frequency):
    cases = _references(root, pid)
    case = next((candidate for candidate in cases if candidate.axis.term == term), cases[0])
    age_col = pid not in {"548", "549", "555"}
    base = ["year", "age", "billed", "paid"] if age_col else ["year", "billed", "paid"]
    if pid in BAINIAN:
        benefits = ["effective", "death", "cash"]
    elif pid in ENDOWMENTS:
        benefits = ["maturity", "death", "cash"]
    elif pid == "534":
        benefits = ["death", "cash"]
    elif pid == "533":
        benefits = ["maturity", "pension", "death", "cash"]
    elif pid in {"532", "537", "555"}:
        benefits = ["pension", "death", "cash"]
    elif pid == "548" and term != "终身":
        benefits = ["cash", "pension", "maturity", "death"]
    else:
        benefits = ["cash", "pension", "death"]
    keys = base + benefits
    headings = [title.split("/") for title in case.headers]
    if len(keys) != len(headings):
        raise ValueError(f"{pid} 说明书表头与定义的演示列数不一致")
    evidence = {}
    for index, key in enumerate(keys):
        if key == "death":
            citation = _death_proof(pid)
        elif key == "cash":
            citation = _cash_proof(pid)
        elif key == "pension":
            citation = _pension_proof(pid, frequency)
        elif key == "maturity":
            citation = _maturity_proof(pid)
        elif key == "effective":
            citation = _proof("terms", 2, "上一保单年度保险金额的2.5%年复利递增", "基本保险金额×1.025^(保单年度－1)。")
        else:
            formula = {
                "year": "保单生效后首个年度为1，逐年递增。",
                "age": "投保年龄加保单年度。",
                "billed": "交费期内每年按输入保费交纳，期满后无当期保费。",
                "paid": "每期保费乘以截至当年已交各期数。",
            }[key]
            citation = _proof("brochure", case.page, headings[index][-1], formula)
        evidence[str(index)] = citation
    return keys, headings, evidence


def _display(value):
    if value is None or isinstance(value, (int, str)):
        return value
    return int(value.to_integral_value(rounding=ROUND_HALF_UP))


@lru_cache(maxsize=8)
def _maturity_death_disclosure(root, axis, premium, year):
    blocks = _json(root / "candidates" / "533" / "brochure.semantics.json")
    for block in blocks:
        conditions = block["conditions"]
        if _reference_axis("533", conditions) != axis or Decimal(conditions["first_row_premium_yuan"]) != premium:
            continue
        column = block["cols"].index("保证利益/身故或全残保险金")
        for index, disclosure in enumerate(block["rows"]):
            if int(disclosure[0]) == year:
                raw = disclosure[column]
                return int(raw.replace(",", "")), {
                    "kind": "brochure", "page": block["page"], "row": index, "column": column,
                    "index_base": 0, "raw": raw, "table": block["table"],
                    "display_only": True,
                    "reason": "完全匹配原案条件与保费，当年缺满期结算前可比较的身故现金价值。",
                }
    return None, None


def compute(pid: str, material_root: Path, request: dict) -> dict:
    _require_product(pid)
    root = Path(material_root)
    with localcontext() as context:
        context.prec = 48
        return _compute(root, pid, request)


def _compute(root, pid, request):
    axis, premium, frequency, basic_rate = _parse_request(root, pid, request)
    basic = basic_rate.apply(premium)
    if pid in BAINIAN:
        basic = Decimal(_display(basic))
    years = _year_count(pid, axis)
    cash_tables = _cash(root, pid) if frequency != "monthly" else {}
    cash_grid = cash_tables.get(axis, {})
    basis_segments = _cash_basis_segments(root, pid, axis, cash_tables)
    keys, headings, evidence = _layout(root, pid, axis.term, frequency)
    rows, gaps, sources, calculation_gaps = [], {}, {}, {}
    pension_to_date = ZERO
    cash_scale = basic if pid in BAINIAN else premium

    for year in range(1, years + 1):
        pension = _pension(pid, axis, year, years, basic, frequency)
        cash, cash_source, cash_gap = _cash_for(pid, frequency, axis, year, years, cash_grid, cash_scale, basis_segments)
        annual = Annual(axis, year, years, premium, basic, cash, pension, pension_to_date)
        pension_to_date += pension
        values = {
            "year": year, "age": axis.age + year, "paid": annual.paid,
            "billed": "-" if pid == "555" and year > axis.pay else annual.billed,
        }
        values.update(_benefits(pid, annual))
        for index, key in enumerate(keys):
            cell = f"{year}:{index}"
            if pid == "533" and key == "death" and annual.final:
                reason = "满期行的现价为满期给付后金额，缺满期结算前可比较的身故或全残现价。"
                original, disclosure = _maturity_death_disclosure(root, axis, premium, year)
                if disclosure is not None:
                    values[key] = original
                    sources[cell] = disclosure
                    calculation_gaps[cell] = reason
                else:
                    gaps[cell] = reason
                continue
            if values[key] is None:
                gaps[cell] = cash_gap if key == "cash" else f"身故或全残给付须比较现金价值。{cash_gap}"
            if key == "cash" and cash_source is not None:
                sources[cell] = cash_source
            if key == "death" and values[key] is not None and cash_source is not None:
                sources[cell] = cash_source
        rows.append([_display(values[key]) for key in keys])

    return {
        "headers": headings, "rows": rows, "notes": _table_notes(pid), "gaps": gaps,
        "evidence": evidence, "sources": sources, "calculation_gaps": calculation_gaps,
        "basic_amount": _display(basic),
        "premium": int(premium) if premium == premium.to_integral_value() else float(premium),
        "basic_amount_source": basic_rate.source("rate"),
    }
