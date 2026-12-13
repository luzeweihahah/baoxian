"""Two-way comparison for already mapped TSV amounts. Independent source and candidate required.

Format: component,term,pay,age,sex,year,value,page,evidence for cash.
Rate: kind,sex,age,pay,period,year,value,page,x,y,evidence.
Coordinates never resolve duplicate or missing business keys.
"""
from collections import Counter
from decimal import Decimal
import gzip
from pathlib import Path
import json
import re
from unicodedata import normalize

def clean(v):
    return ''.join(normalize('NFKC',v).split())
def label(v):
    v=clean(v)
    if v in ('男','男性'):return '男'
    if v in ('女','女性'):return '女'
    if v in ('一次性支付','一次交清','趸交','趸缴'):return 'single'
    if v in ('终身','保终身','终身寿险','至终身'):return '终身'
    if v in ('首个保单周年日起领','合同生效后的首个保单周年日','首个保单周年日'):return '首个保单周年日起领'
    return v

def number(v):
    raw=normalize('NFKC',v).strip()
    if not raw:return ('blank','')
    if re.fullmatch(r'#+',raw):return ('missing',raw)
    if raw in ('-','—','–','/'):return ('marker',raw)
    if not re.fullmatch(r'[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?',raw):
        raise ValueError('invalid value '+repr(v))
    return ('amount',Decimal(raw.replace(',','')))

def load(path,kind):
    values={}
    empty={}
    duplicates=[]
    invalid=[]
    n=9 if kind=='cash' else 11
    with gzip.open(path,'rt',encoding='utf-8-sig') as fp:
        for j,line in enumerate(fp,1):
            parts=line.rstrip('\r\n').split('\t',n-1)
            if len(parts)!=n:raise ValueError((j,parts))
            key=tuple(map(label,parts[:6]))
            try:
                if any(v in ('','?','null','None') for v in key):invalid.append([j,key])
                typ,val=number(parts[6])
                # Some exports preserve an explicit printed mark in evidence
                # while leaving the amount empty. It must never become a zero.
                if kind=='rate' and typ=='blank' and '|status=dash|' in parts[-1]:
                    mark=re.search(r'\|raw=([^|]*)',parts[-1])
                    if not mark or number(mark[1])[0]!='marker':raise ValueError('unproven dash')
                    typ,val=number(mark[1])
                row=(typ,val,int(parts[7]),*parts[8:])
                if key in values or key in empty:duplicates.append([key,j,parts[7:]])
                if typ=='amount':values[key]=row
                else:empty[key]=row
            except ValueError:invalid.append([j,key,parts[6:]])
    return values,empty,duplicates,invalid

def compare(left,right,locate=None,write=None):
    counts=Counter()
    for k,src in left.items():
        out=right.get(k)
        if out is None:reason='absent'
        elif out[0:2]!=src[0:2]:reason='value'
        elif out[2]!=src[2]:reason='page'
        elif locate and not locate(src,out):reason='position'
        else:reason='equal'
        counts[reason]+=1
        if write and reason!='equal':write([reason,k,src,out])
    for k,out in right.items():
        if k not in left:
            counts['extra']+=1
            if write:write(['extra',k,None,out])
    return dict(counts)

def passed(counts):
    return counts.get('equal',0)>0 and not any(n for k,n in counts.items() if k!='equal')

def controls(ref,actual,locate):
    shared=[k for k in ref if k in actual and ref[k][:3]==actual[k][:3] and (not locate or locate(ref[k],actual[k]))][:20]
    if not shared:return {}
    a,b=({k:items[k] for k in shared}for items in (ref,actual))
    k=shared[0];item=b[k]
    tests={'original':passed(compare(a,b,locate))}
    for reason in ('amount','axis','drop','extra','page','amount_kind'):
        copy=b.copy()
        if reason=='amount':copy[k]=(item[0],item[1]+1,*item[2:])
        if reason=='page':copy[k]=(item[0],item[1],item[2]+1,*item[3:])
        if reason=='axis':copy[k[:2]+('changed',)+k[3:]]=copy.pop(k)
        if reason=='amount_kind':copy[('other_measure',)+k[1:]]=copy.pop(k)
        if reason=='drop':copy.clear()
        if reason=='extra':copy[('unexpected',)+k[1:]]=item
        tests[reason]=not passed(compare(a,copy,locate))
    return tests

