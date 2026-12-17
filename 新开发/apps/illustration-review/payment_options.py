"""交费约束取自已接入同版的基础费率，0 表示一次性交清。

payment_rules.json 按原生费率的有效观察值分组。去除交清增额净保费、
保单年度及重复角色，只保留实际选项。年龄和性别不作默认推断。
#112 的期限另核 564 第 1、4 页和 565 第 2 页，费率依据 567。
#415 至 18 周岁与固定年限分开，即使两者实际缴费次数相同。
"""
from copy import deepcopy
from functools import lru_cache
import json
from pathlib import Path


# 这四项的原生登记限于部分条件，不能把案例覆盖范围说成条款限制。
_PARTIAL = {115, 217, 360, 364}


@lru_cache(maxsize=1)
def _catalog():
    return json.loads(Path(__file__).with_name('payment_rules.json').read_text(encoding='utf-8'))


def for_product(pid):
    """返回基础费率支持的场景和逐期投保年龄，不要求调用方预先补齐其他字段。"""
    return deepcopy(_catalog().get(str(pid), []))


def _integer(value):
    if type(value) is int:
        return value
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) < 5:
        return int(value)
    return None


def _possible(rows, fields):
    # 空白、未给的可选条件是通配。若其他轴本身没有匹配，交还对应的
    # 期间/年龄/费率检查处理，同时保留已能确定的交费年限约束。
    age = _integer(fields.get('age'))
    extra = fields.get('scenario_axes')
    supplied = {**(extra if isinstance(extra, dict) else {}), **fields}
    if age is not None and _integer(fields.get('coverage_years')) is not None:
        supplied.setdefault('education_end_age', age + _integer(fields['coverage_years']))
    match = set()
    demographic = set()
    all_terms = set()
    for row in rows:
        axes = row['axes']
        eligible = {int(t) for t, ages in row['ages'].items() if age is None or age in ages}
        all_terms.update(map(int, row['ages']))
        if supplied.get('sex') not in (None, '', axes.get('sex')):
            continue
        demographic.update(eligible)
        for key, expected in axes.items():
            value = supplied.get(key)
            if value is None or value == '':
                continue
            if type(expected) is int:
                value = _integer(value)
            if value != expected:
                break
        else:
            match.update(eligible)
    # 保障期间不匹配时仍由原有合同检查处理，不强制用户先填保障期间。
    if not demographic and age is not None and supplied.get('sex') in (None, '', 'male', 'female'):
        return set()
    return match or demographic or all_terms


def validate(pid, fields):
    """仅校验调用方指明的交费方式或年数。年交未填年数时允许继续补录。"""
    rows = _catalog().get(str(pid))
    if not rows:
        return
    mode = fields.get('payment_mode')
    years = fields.get('payment_years')
    if mode in (None, '') and years in (None, ''):
        return
    if mode not in (None, '', 'annual', 'single'):
        raise ValueError('当前试算支持一次性交清或期交，请核对交费方式。')
    if years not in (None, ''):
        years = _integer(years)
        if years is None or years < 0:
            raise ValueError('缴费年数须为整数，请按可选交费期间填写。')
    else:
        years = None
    # 部分冻结案把明确标为 single 的一次缴费记作 1，期交 1 年仍不合法。
    if mode == 'single' and years not in (0, 1, None):
        raise ValueError('一次性交清（趸交）无需填写期交的缴费年数。')
    available = _possible(rows, fields)
    if mode == 'single':
        years = 0
    if years is None and mode == 'annual' and any(int(t) > 0 for r in rows for t in r['ages']):
        return
    if years in available and not (mode == 'annual' and years == 0):
        return
    if not available:
        raise ValueError('当前投保年龄与性别组合没有对应的基础费率，请核对投保条件。')
    choices = '、'.join('一次性交清（趸交）' if n == 0 else f'{n}年交'
                       for n in sorted(available))
    reason = ('当前登记的基础费率仅覆盖部分条件' if int(pid) in _PARTIAL
              else '所选交费方式或缴费年数与当前费率条件不符')
    raise ValueError(f'{reason}，可选交费期间为{choices}。')
