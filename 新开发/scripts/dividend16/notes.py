"""Retain captioned notes after the last physical segment and any continuation."""
import re
import pdfplumber
def collect(path,segment):
    result=[]
    with pdfplumber.open(path) as doc:
        start=segment['page']
        for n in range(start,min(start+1,len(doc.pages))+1):
            page=doc.pages[n-1]
            if n==start:
                page=page.crop((0,segment['ys'][-1]+1,page.width,page.height-18))
            text=page.extract_text()
            text=re.split('投保人声[明眀]|投保人签名|本资料仅供参考|本产品说明书供了解|本公司声明|声明：本人',text)[0]
            lines=[]
            for line in text.splitlines():
                line=line.strip()
                if not line or re.fullmatch(r'(第\s*)?\d+\s*(页.*)?',line):continue
                if '产品说明书' in line and ('保险（分红型）' in line or '人寿产品说明书文稿' in line):continue
                if '产品说明书' in line and ('新版' in line or '总第' in line or '保险股份有限公司' in line):continue
                lines.append(line)
            body=''.join(lines)
            if not body:continue
            if not result:
                m=re.search(r'(?:注|特别说明|本公司重要声明)[:：]',body)
                if not m:continue
                body=body[m.end():]
            for note in re.split(r'(?<![0-9])(?=[1-9][、.](?![0-9]))',body):
                if note.strip():result.append(dict(kind='source_note',page=n,source_ref='brochure',text=note.strip()))
    if not result:raise ValueError('unresolved table notes '+str(path))
    return result
