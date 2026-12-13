"""Independent control for the A rider. Read the four original layouts, not the new snapshot."""
from collections import defaultdict
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re

DEV = Path(__file__).resolve().parents[2]
SOURCE = DEV / 'verified-materials/batch50-20261212'
WORK = DEV / '.runtime/intake-266'
OUT = WORK / 'independent'
PID = 266
SEX = {'女': 'female', '男': 'male'}
SAMPLES = [('male', 0, 0, 25), ('male', 0, 5, 30)]


def read(path):
    return json.loads(path.read_bytes())


def save(path, value):
    path.parent.mkdir(exist_ok=True, parents=True)
    text = json.dumps(value, ensure_ascii=False, default=str, allow_nan=False, indent=2)
    tmp = path.with_suffix(path.suffix+'.tmp')
    tmp.write_text(text+'\n', encoding='utf8')
    tmp.replace(path)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def lookup(document, page_index):
    # Reconstruct business keys directly from physical grid rows across continuation pages.
    layout = read(SOURCE / document['layout'])
    assert layout['source_sha256'] == document['sha256']
    assert '每10000元基本保险金额' in layout['tables'][0]['grid'][0][0][0]
    values = {}
    for table in layout['tables']:
        for index, row in enumerate(table['grid']):
            if row[0][0] not in SEX:
                continue
            sex, pay, age_end, issue, *year, amount = (cell[0] for cell in row)
            age = 0 if issue == '出生满30日且不满1周岁' else int(issue)
            n = 0 if pay == '一次交清' else int(pay.removesuffix('年交'))
            end = int(age_end.removeprefix('至').removesuffix('周岁'))
            key = (SEX[sex], age, n, end, *map(int, year))
            assert key not in values, (key, table['page'], index)
            values[key] = Decimal(amount)
            view_key = '|'.join(map(str,key[:4]))
            page_index[view_key][year[0] if year else 'premium'] = table['page']
    assert len(values) == document['readable']
    return values


class Reference:
    def __init__(self):
        self.product = next(row for row in read(SOURCE/'catalog.json')['products'] if row['id']==PID)
        self.docs = self.product['documents']
        for kind, doc in self.docs.items():
            assert digest(SOURCE / doc['pdf']) == doc['sha256'], kind
        self.pages = defaultdict(dict)
        self.rates = lookup(self.docs['rate_table'], self.pages)
        self.cash = lookup(self.docs['cash_value_table'], self.pages)
        assert set(self.cash) == {(*k, year) for k in self.rates for year in range(1,k[3]-k[1]+1)}
        self.brochure = read(SOURCE / self.docs['prospectus']['layout'])
        assert self.brochure['source_sha256'] == self.docs['prospectus']['sha256']
        self.printed = {}
        self.headers = {}
        self.notes = {}
        for key, table in zip(SAMPLES, self.brochure['tables'], strict=True):
            self.headers[key] = [re.sub(r'\s+', '', v[0]) for v in table['grid'][0]]
            self.printed[key] = {int(row[0][0]): [Decimal(v[0]) for v in row] for row in table['grid'][1:]}
            page = next(p for p in self.brochure['pages'] if p['page_number']==table['page'])
            text = page['raw_text']
            notes = re.findall(r'注\s*\d+\s*：.*?。', text, re.S)
            self.notes[key] = [dict(page=table['page'], text=n.replace('\n','')) for n in notes]

    def expected(self, key, basic):
        # Prospectus PDF pp. 2–3, example notes on pp. 6–7. The three benefits are independent.
        sex, age, pay, end = key
        unit = Decimal(basic) / 10000
        premium = self.rates[key]*unit
        rows = {}
        for y in range(1, end-age+1):
            attained = age+y-1
            paid = min(pay or 1, y)*premium
            cash = self.cash[(*key,y)]*unit
            rows[y] = [y, attained, premium if y <= (pay or 1) else 0, paid, cash,
                       basic*(2 if attained < 18 else 1),
                       basic*Decimal('0.6') if attained < 18 else 0, max(paid,cash)]
        return rows

    def choices(self, axis):
        rows = defaultdict(lambda: defaultdict(list))
        for sex, age, pay, end in self.rates:
            rows[sex,end][str(pay)].append(age)
        return [dict(axes={'sex': sex, axis: end}, ages={n:sorted(a) for n,a in group.items()})
                for (sex,end),group in rows.items()]

    def baseline(self):
        original = []
        for key,printed in self.printed.items():
            expected = self.expected(key, 200000)
            differences = [(y,i,real,value) for y,row in printed.items()
                           for i,(real,value) in enumerate(zip(row, expected[y],strict=True)) if real!=value]
            original.append(dict(key=key, years=len(printed), columns=len(self.headers[key]),
                                 cells=sum(map(len,printed.values())), differences=differences,
                                 notes=len(self.notes[key]), annual=expected[1][2], final=expected[len(expected)]))
        return dict(product=PID, name=self.product['name'], original=original, rates=len(self.rates),
                    cash=len(self.cash), basis=10000, sha256={k:v['sha256'] for k,v in self.docs.items()})


if __name__ == '__main__':
    ref = Reference()
    baseline = ref.baseline()
    save(OUT/'source.json',baseline)
    print(baseline['name'],[(r['cells'],len(r['differences']),r['notes']) for r in baseline['original']])
    assert not any(r['differences'] for r in baseline['original'])
