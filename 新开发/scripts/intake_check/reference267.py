"""Control amounts for 中邮臻享一生（心意A款）, independent of generated rules and scenarios."""
import gzip
import json
from decimal import Decimal as D, ROUND_HALF_UP
from collections import defaultdict
from reference266 import DEV, SOURCE, SEX, digest, read, save

PID = 267
WORK = DEV/'.runtime/intake-267'
OUT = WORK/'independent'
ORIGINAL = ('female',40,5)
COLUMNS = 18
ROLE = ('lifetime_basic_amount','lifetime_paid_up_net_premium','lifetime_cash','lifetime_paid_up_cash')


def yuan(x):
    return int(D(x).quantize(D(1),rounding=ROUND_HALF_UP))


def read_physical(doc, roles, table_roles):
    """Join by the insured/payment/year key, not by the order in the compressed revision."""
    source = read(SOURCE/doc['layout'])
    assert source['source_sha256']==doc['sha256']
    result = {name:{} for name in roles}
    physical = {}
    role = None
    for table in source['tables']:
        for row in table['grid']:
            first = row[0][0]
            if first.startswith('中邮'):
                assert '1000元' in first
                role = roles[int('交清增额' in first)]
                continue
            if first not in SEX:
                continue
            table_roles[table['table_id']]=role
            raw = [c[0].strip() for c in row]
            sex, pay, issue, *year, amount = raw
            age = 0 if issue=='出生满30日且不满1周岁' else int(issue)
            key = (SEX[sex],age,int(pay.removesuffix('年交')),*map(int,year))
            assert key not in result[role]
            result[role][key] = D(amount)
            physical[(role,*raw[:-1])] = (D(amount),table['page'])
    assert len(physical)==doc['readable']
    for revision in doc['revisions']:
        with gzip.open(SOURCE/revision) as f:
            for line in f:
                item = json.loads(line)
                assert physical.pop(tuple(item['key']))==(D(item['value']),item['page'])
    assert not physical
    return result


class Reference:
    def __init__(self):
        self.product=next(x for x in read(SOURCE/'catalog.json')['products'] if x['id']==PID)
        self.docs=self.product['documents']
        for d in self.docs.values():
            assert digest(SOURCE/d['pdf'])==d['sha256']
        self.table_roles={}
        data=read_physical(self.docs['rate_table'], ROLE[:2],self.table_roles)
        data.update(read_physical(self.docs['cash_value_table'],ROLE[2:],self.table_roles))
        self.rates,self.net,self.cash,self.paid_cash=[data[r] for r in ROLE]
        self.years=defaultdict(list)
        for key in self.cash:
            self.years[key[:3]].append(key[-1])
        assert self.net.keys()==self.cash.keys()==self.paid_cash.keys()
        assert self.rates.keys()==self.years.keys()
        for key,years in self.years.items():
            assert years==list(range(1,max(years)+1)),key
        self.layout=read(SOURCE/self.docs['prospectus']['layout'])
        table,=[t for t in self.layout['tables'] if t['column_count']==COLUMNS]
        self.table=table
        self.printed={int(row[0][0]):[int(c[0].replace(',','')) for c in row] for row in table['grid'][2:]}
        assert len(self.printed)==16 and table['page']==7
        intro=''.join(self.layout['pages'][6]['raw_text'].split())
        assert all(x in intro for x in ('40周岁','张女士','5年交','年交保险费10万元','438400元','终身'))
        method=''.join(self.layout['pages'][4]['raw_text'].split())
        assert '采用现金红利的方式' in method and '红利实现方式为购买交清增额保险' in method

    def amounts(self,key,premium,year,annual,cumulative):
        """No compounding a rounded annual addition back into a published balance."""
        _,age,pay=key
        start=age+year-1
        ratio=D('1.6') if start<=40 else D('1.4') if start<=60 else D('1.2')
        unit=D(premium)/1000
        paid=min(year,pay)*D(premium)
        basic=self.rates[key]*unit
        cash=self.cash[(*key,year)]*unit
        step=D('1.0175')**(year-1)
        death=max(paid if start<18 else paid*ratio,cash)
        if year>pay and start>=18:
            death=max(death,basic*step)
        increment=D(cumulative)*self.paid_cash[(*key,year)]/1000
        additional_death=increment
        if year>pay and start>=18:
            additional_death=max(increment,D(cumulative)*step)
        return [year,start,D(premium) if year<=pay else 0,paid,cash,death,
                0,annual,0,cumulative,0,increment,0,additional_death,
                cash,cash+increment,death,death+additional_death]

    def control(self):
        errors=[]
        rounded=0
        for year,row in self.printed.items():
            expected=self.amounts(ORIGINAL,100000,year,row[7],row[9])
            for j,(got,value) in enumerate(zip(expected,row,strict=True)):
                if yuan(got)!=value:
                    errors.append((year,j,got,value))
                elif got!=value:
                    rounded+=1
        return dict(pid=PID,roles=dict(zip(ROLE,map(len,(self.rates,self.net,self.cash,self.paid_cash)))),
                    pages={k:d['id'] for k,d in self.docs.items()},cells=len(self.printed)*COLUMNS,
                    compared_formula_cells=len(self.printed)*(COLUMNS-2),disclosed_inputs=len(self.printed)*2,
                    rounded=rounded,errors=errors)

    def illustration_curve(self, pay, end):
        """Independent annuity-flow reconstruction. No importing the presentation engine."""
        anchors = {y:(D(row[7]),D(row[9])) for y,row in self.printed.items()}
        flows = {year:annual for year,(annual,_) in anchors.items()}
        ordered = sorted(anchors)
        closing = {}
        for a,b in zip(ordered,ordered[1:]):
            if b==a+1:
                continue
            # The last year's flow is already present in the closing balance.
            budget = anchors[b][1]-anchors[a][1]-flows[b]
            if a>=max(pay,ORIGINAL[2]):
                # All these years have the same paid-in ratio. The exact subtotal is
                # known even when the geometric weights are irrational.
                closing[b-1]=(a,budget*pay/ORIGINAL[2])
            ratio = (flows[b]/flows[a])**(D(1)/(b-a))
            weights = [ratio**k for k in range(b-a-1)]
            for y,w in enumerate(weights,a+1):
                flows[y] = budget*w/sum(weights)
        total=D(0)
        balances={}
        for y in range(1,end+1):
            amount = flows.get(y,flows[ordered[-1]]) * min(y,pay)/min(y,ORIGINAL[2])
            total += amount
            if y in closing:
                start,subtotal=closing[y]
                assert abs(balances[start]+subtotal-total)<D('1e-12')
                total=balances[start]+subtotal
            if y in anchors and (pay==ORIGINAL[2] or y<=min(pay,ORIGINAL[2])):
                assert abs(total-anchors[y][1]) < D('1e-12')
                total=anchors[y][1]
            balances[y]=total
            yield y,amount,total


if __name__=='__main__':
    item=Reference().control()
    save(OUT/'source.json',item)
    print(item['roles'],len(item['errors']),item['errors'][:3])
