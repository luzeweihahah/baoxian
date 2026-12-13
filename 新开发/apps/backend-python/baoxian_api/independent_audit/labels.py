"""Closed vocabulary for comparison. Unknown dimensions must not turn into defaults."""
import re
from decimal import Decimal
from unicodedata import normalize


def compact(s):
    return ''.join(normalize('NFKC', str(s)).split()).lower()


def value(s):
    s = normalize('NFKC', str(s)).strip()
    if not s:
        return ('blank', '')
    if re.fullmatch(r'[-+]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?', s):
        return ('number', Decimal(s.replace(',', '')))
    if s in ('—', '-', '/', '–'):
        return ('marker', s)
    return ('unknown', s)


def axis(path):
    name = ''.join(path)
    if re.fullmatch(r'(?:保单|保险|policy)?(?:年度|年数|年次|year)(?:末|初)?(?:/年龄)?', name):
        return 'year'
    if re.fullmatch(r'(?:被保险人)?(?:保单年度末|年度末|年末|达到|到达|attained)?(?:已达)?(?:年龄|age)(?:\(周?岁\))?', name):
        return 'age'
    return None


def year(s):
    m = re.fullmatch(r'(\d{1,3})(及以上|\+|/\d{1,3})?', compact(s))
    return int(m[1]) if m else None


def facts(lines):
    """Keep conflicts, including disagreement between different evidence fields."""
    # Join wrapped prose, but never fuse e.g. "示例1" and "40周岁" into "140周岁".
    s = re.sub(r'(?<=\d)\n+(?=\d)', '|', '\n'.join(compact(line) for line in lines))
    s = re.sub(r'(?<=\d),(?=\d{3}(?:\D|$))', '', s.replace('\n', ''))
    patterns = {
        'case': r'(?:示例表?|案例|例子|case)[:第(]?([一二三四五六七八九十\d]+)(?!\d|周?岁)',
        'age': r'(?<![至满\d])(\d{1,3})周?岁',
        'plan': r'保障方案([一二三四五六七八九十\d])',
        'payment_years': r'[缴交]费期(?:间)?:?为?(\d+)年',
        'end_age': r'(?:至(?:被保险人|(?:儿子|女儿).{1,3})?年满|保至小[\u4e00-\u9fff])(\d+)周?岁',
        'start_age': r'(?:自(?:被保险人)?|首个养老保险金领取日:?被保险人)年满(\d+)周?岁',
        'term': r'((?:[一二三四五六七八九十]+|\d+)年[交缴](?!费期)|趸[交缴])',
        'premium': r'(?<!豁免)(?:年[缴交](?:保险费|保费)?|首年保费|(?:一次性?交[清费]|趸交)(?:保险费)?|premium):?为?(\d+(?:\.\d+)?万?)',
        'waived_premium': r'豁免年交保险费:?(\d+(?:\.\d+)?万?)',
        'insured': r'(?:基本保(?:险金)?额|coverage):?为?(\d+(?:\.\d+)?万?)',
        'single_pay': r'(一次性?交[清费]|趸交)',
        'frequency': r'(年领|月领|季领|半年领)',
        'payout': r'(累积生息|现金领取|购买交清(?:增额保险|保额))',
        'responsibility': r'(基本保险责任|可选(?:保险)?责任[一二三四五六七八九\d]?|必选保险责任)',
        'duration': r'(?:保险期间:?为?|保至)(至?\d+周?岁|\d+年|至?终身|主合同的剩余保险期间)',
        'unit': r'(?:单位|unit):?(?:人民币)?\(?(万元|千元|元|美元|港元|cny|usd)',
        'basis': r'每(\d+万?元(?:基本保险金额|保费|保险费)?)',
    }
    result = {}
    # A retirement/start age is a different business dimension from the issue age.
    start_age = re.compile(r'(?:领取起始年龄|起领年龄|开始领取年龄)[:为]*(\d{1,3})周?岁')
    for k, pattern in patterns.items():
        vals = set(re.findall(pattern, start_age.sub('|',s) if k=='age' else s))
        if k=='start_age':
            vals.update(start_age.findall(s))
        if k=='payment_years':
            vals.update(re.findall(r'(?:^|[，,。:;、])(?:交|缴)(\d{1,2})年(?=[,。;、]|$)', s))
        if vals:
            result[k] = sorted(vals)
    for k in ('premium', 'insured', 'waived_premium'):
        if k in result:
            result[k] = sorted({format((Decimal(v.removesuffix('万')) * (10000 if v.endswith('万') else 1)).normalize(), 'f')
                                for v in result[k]})
    if 'term' in result:
        years = set(result.get('payment_years', []))
        for term in result.pop('term'):
            if term.startswith('趸'):
                result['single_pay'] = ['趸交']
            else:
                years.add(term[:-2])
        if years:
            result['payment_years'] = sorted(years)
    sexes = set()
    if re.search('男|先生', s):
        sexes.add('男')
    if re.search('女|女士', s):
        sexes.add('女')
    if sexes:
        result['sex'] = sorted(sexes)
    # The insured can be a child, while the named adult is the policyholder.
    children = set(re.findall(r'为(刚满百天|\d+周?岁)的(儿子|女儿)(?=投保|.{1,5}选择)', s))
    if len(children) == 1:
        desc, child = next(iter(children))
        result['insured_role'] = [child]
        result['sex'] = ['男' if child == '儿子' else '女']
        result['age'] = ['0' if desc == '刚满百天' else re.match(r'\d+', desc)[0]]
        result['age_evidence'] = [desc]
    elif '为自己' in s and ('指定' in s or '受益人' in s):
        owner = re.findall(r'(先生|女士)(?:\(\d+周?岁\))?为自己', s)
        if len(set(owner)) == 1:
            result['sex'] = ['男' if owner[0] == '先生' else '女']
    if 'single_pay' in result:
        result['single_pay'] = ['趸交']
    # Preserve the event label with its age. A diagnosis in a hypothetical
    # benefit example does not change age at issue.
    events = re.findall(r'在(\d+)周?岁首次(?:确诊|发生)([^,。;]{2,30})[,。;]', s)
    if events and len(events) == len(set(events)):
        remaining = set(result.get('age', [])) - {age for age, label in events}
        if len(remaining) == 1:
            result['age'] = list(remaining)
            result['event_ages'] = ['|'.join(sorted(label+'@'+age for age, label in events))]
    # Keep each named policy and its amount together. Ambiguity remains
    # blocking unless every amount is attributed to one distinct contract.
    policies = re.findall(
        r'(?:投保了?(?!举例|示例)|[,。])([^,。:]{3,55}(?:保险|寿险)(?:\([^()]{1,12}\))?)[,的]基本保险金额:?为?(\d+(?:\.\d+)?万?)元', s)
    if len(policies) > 1 and len({name for name, amount in policies}) == len(policies):
        pairs = [(name, format((Decimal(v.removesuffix('万')) * (10000 if v.endswith('万') else 1)).normalize(), 'f'))
                 for name, v in policies]
        if {amount for name, amount in pairs} == set(result.get('insured', [])):
            result['policy_amounts'] = ['|'.join(name+'='+amount for name, amount in pairs)]
            del result['insured']
    people = set(re.findall(r'被保险人([一二三四]):?[^:]{1,20}性别:?([男女])投保年龄:?(\d+)周?岁', s))
    if len(people) >= 2 and len({m[0] for m in people}) == len(people):
        for ordinal, sex, age in sorted(people):
            result['insured_'+ordinal] = [sex+age]
        if {m[1] for m in people} == sexes and {m[2] for m in people} == set(result.get('age', [])):
            if len(result['age']) > 1:
                result.pop('age')
            result.pop('sex')
    if '基本保险责任' in result.get('responsibility', []) and re.search(
            r'基本保险责任(?:[、,和及+]|以及)可选', s):
        # A wrapped option name may straddle adjacent labelled premium cells.
        scope = re.sub(r'(?:年交保险费|基本保险金额):?\d+(?:\.\d+)?万?元', '', s)
        options = set(re.findall(r'可选(?:保险)?责任([一二三四五六七八九\d])', scope))
        if options and len(options) == scope.count('可选'):
            result['responsibility'] = ['基本+' + '+'.join(sorted(options))]
    return result
