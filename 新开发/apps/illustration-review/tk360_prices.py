"""泰康岁月有约2026，#360 已登记条件的交清增额原格。

914 第6、7页给出各保单年度末购买每千元交清增额所需净保险费。
915 第10、11页给出每千元交清增额基本保险金额的现金价值。
条款912第4、5页及说明书913第3、4页未列起领后停购，净费率延续到第65年。
末年无购买费率，不外推。现金价值第66年明确为零，年域止于106周岁。
直接运行本模块可核对本地 PDF 源文件、行标、逐年列位置和冻结数据。
"""
from decimal import Decimal
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re


@lru_cache(maxsize=1)
def _tables():
    return json.loads(Path(__file__).with_suffix('.json').read_text(encoding='utf-8'))


def prices(data):
    """按条件取每元交清增额的价格。仅返回原表有值的合同年度。"""
    fields = data if isinstance(data, dict) else {
        key: getattr(data, key, None) for key in (
            'age', 'sex', 'coverage_years', 'payment_years', 'payment_mode',
            'scenario_axes', 'annuity_start_age', 'annuity_frequency')}
    axes = fields.get('scenario_axes') or {}
    start = axes.get('annuity_start_age', fields.get('annuity_start_age'))
    freq = axes.get('annuity_frequency', fields.get('annuity_frequency'))
    out = {'purchase': {}, 'cash_value': {}}
    if (fields.get('age') != 40 or fields.get('sex') != 'male' or
            fields.get('payment_years') != 5 or fields.get('payment_mode') not in (None, 'annual') or
            fields.get('coverage_years') not in (None, 66) or freq not in (None, 'annual') or
            start not in (60, 65, '60', '65')):
        return out
    tables = _tables()
    for role in out:
        values = tables['rows'][str(start)][role]['per_1000']
        out[role] = {y: Decimal(v) / 1000 for y, v in enumerate(values, 1) if v is not None}
    return out


def _read_originals(root):
    """只读复核两份原件。逐位按字符横坐标归列，避免相邻零格粘连。"""
    import pypdfium2 as pdf

    entries = {str(start): {} for start in (60, 65)}
    files = {}
    for doc_id, role, title, first_page in (
            (914, 'purchase', '交清增额费率表', 6),
            (915, 'cash_value', '交清增额现金价值表', 10)):
        path = root / f'{doc_id}.pdf'
        files[str(doc_id)] = sha256(path.read_bytes()).hexdigest()
        with pdf.PdfDocument(str(path)) as doc:
            for offset, start in enumerate((60, 65)):
                page_no = first_page + offset
                page = doc[page_no - 1]
                text = page.get_textpage()
                raw = text.get_text_range()
                assert title in raw[:60] and '1000元交清增额基本保险金额' in raw[:100]
                assert '保险期间 交费期间 投保年龄 性别 起领年龄' in raw[:110]
                prefix = f'保至106周岁 5 40 男 {start} '
                assert raw.count(prefix) == 1
                left = raw.index(prefix) + len(prefix)
                values = raw[left:].splitlines()[0]
                headers = list(re.finditer(r'第(\d+)保单年度末?', raw[:raw.index('保至106周岁')]))
                assert [int(m[1]) for m in headers] == list(range(1, 106 if doc_id == 914 else 107))
                centers = [(text.get_charbox(m.start())[0] + text.get_charbox(m.end()-1)[2])/2
                           for m in headers]
                columns = [''] * len(centers)
                for i, digit in enumerate(values):
                    if digit.isspace():
                        continue
                    assert digit.isdecimal()
                    box = text.get_charbox(left + i)
                    x = (box[0] + box[2])/2
                    col = min(range(len(centers)), key=lambda k: abs(x - centers[k]))
                    assert abs(x - centers[col]) < .45 * (centers[1] - centers[0])
                    columns[col] += digit
                length = 65 if role == 'purchase' else 66
                assert all(columns[:length])
                if doc_id == 915:
                    assert all(x == '0' for x in columns[length:])
                else:
                    assert not any(columns[length:])
                entries[str(start)][role] = dict(document=doc_id, page=page_no,
                    row_key=prefix.strip(), per_1000=list(map(int, columns[:length])))
    return dict(sha256=files, rows=entries)


if __name__ == '__main__':
    from types import SimpleNamespace

    originals = Path(__file__).resolve().parents[2] / '.runtime/illustration-review/originals'
    assert _read_originals(originals) == _tables()
    for age, purchase, cv in [(60, '28.821', '15.193'), (65, '24.544', '12.395')]:
        example = dict(age=40, sex='male', payment_years=5,
                       scenario_axes={'annuity_start_age': age, 'annuity_frequency': 'annual'})
        result = prices(example)
        assert result == prices(SimpleNamespace(**example))
        assert result['purchase'][1] == Decimal(purchase)
        assert result['cash_value'][1] == Decimal(cv)
        assert result['purchase'][65] == Decimal('1.2') and 66 not in result['purchase']
        assert result['cash_value'][64] == Decimal('1.182')
        assert result['cash_value'][65] == result['cash_value'][66] == 0
        for changes in [dict(age=41), dict(sex='female'), dict(payment_years=3),
                        dict(payment_mode='single'), dict(scenario_axes={}),
                        dict(scenario_axes={'annuity_start_age': 70})]:
            assert prices({**example, **changes}) == {'purchase': {}, 'cash_value': {}}
    print('原件、行标与 262 个合同年度价格原格、适用条件及缺格检查通过。')
