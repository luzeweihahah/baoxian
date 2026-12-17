"""Match section endpoints and heading prefixes to printed lines. Keep all unmodified text."""
from support import *
from difflib import SequenceMatcher
def unify(s):
    return re.sub(r'[\s\u3000\uf000-\uf8ff]|\(cid:\d+\)','',tidy(s))
def glyphs(s):
    return ''.join(v for v in unify(s).lower() if v.isalnum() or v in '%‰')
def headings(i):
    src=read(JOB/'terms-revision'/(i+'.json'))['sections']
    result=[]
    for j,s in enumerate(src):
        rows=s['text'].splitlines()
        title=tidy(rows[0]).removeprefix(s['number'])
        if s['number'][0].isdigit() and '.' not in s['number']:title=tidy(rows[0])
        if s['number']=='附表' and not title.strip(':'):title=tidy(rows[1])
        if s['number']=='附件':title=tidy(rows[0])
        if s['number'].startswith('第'):
            title=title.strip(':')
        printed=[unify(t) for t in rows[:30]]
        printed[0]=title
        for v in read(JOB/'visual-clause-decisions.json'):
            if v['source']==SOURCES[i,'terms'] and v['page']==s['page'] and v['number']==s['number']:
                check(sha(JOB/v['image'])==v['digest'] and title.startswith(v['extracted']),'review binding')
                printed[0]=v['printed']
        end=s['end_page']
        if j+1<len(src) and end==src[j+1]['page'] and src[j+1]['number']=='第一条' and any('基本条款'in t for t in rows[-3:]):
            end-=1
        tokens=[unify(line.split()[0]) if line.strip() else '' for line in rows[:30]]
        result.append(dict(**{k:s[k]for k in ['page','number','line','text']},end_page=end,heading_lines=printed,first_words=tokens))
    return result
def prefixes(a,title):
    # The line at the number must begin with the heading. Only a wrap at
    # a line boundary may interrupt the left heading column.
    title=unify(title)
    pos=0;parts=[]
    for j,t in enumerate(a['heading_lines']):
        if not title[pos:]:break
        n=len(os.path.commonprefix([title[pos:],t]))
        if n==0:
            if j==0:break
            # Titles printed in a narrow column can resume below a footnote
            # or across the next page. Accept only a complete remaining label
            # at the printed line start and a candidate heading prefix.
            if not parts or not any(x and title[pos:].startswith(x) for x in a['first_words'][j+1:]):break
            continue
        parts.append(t[:n]);pos+=n
    return pos==len(title)and bool(title),parts
def compare(ref,candidates):
    issues=[];record=[]
    if len(ref)!=len(candidates):issues.append('section-count')
    for j,(a,b)in enumerate(zip(ref,candidates)):
        errors=[]
        if a['number']!=b['number'] or a['page']!=b['page']:errors.append('anchor')
        ok,parts=prefixes(b,a['title'])
        if not ok:errors.append('title')
        end=a['end_page']
        why=''
        if end==b['end_page']+1 and a['end_line']==1 and j+1<len(ref) and ref[j+1]['page']==end:
            last=unify(a['text'].splitlines()[-1])
            if re.search(r'(?:第\d+页|页共\d+页|条款$|保险合同$|^-?\d+-?$)',last):
                end-=1;why='page-running-header'
        if b['end_page']!=end:errors.append('end')
        if errors:issues.append([j,a['number'],errors,a['title'],b['heading_lines'][0][:30]])
        record.append(dict(index=j,number=b['number'],page=b['page'],end=b['end_page'],part=a['part'],heading_from_print=parts,
                       heading_candidate_raw=b['heading_lines'][0][:48],heading_review=a['title'],end_adjustment=why,issues=errors))
    return issues,record
def run():
    folder=JOB/'blind-text'
    f=folder/'manifest.json'
    check(sha(f)=='e07d16d79a1a658c5043cbdd00d1f88d5bd7be80cb20b4ce086dd1c69a4cc68f','text pin')
    for name,x in read(f)['files'].items():
        check(sha(folder/name)==x,name)
    out=[]
    for i in IDS:
        doc=read(folder/(i+'.terms.json'));native=grid(i,'terms')
        check(doc['sha256']==SOURCES[i,'terms']==native['source_sha256'],i)
        pages=[]
        for n,(l,r)in enumerate(zip(doc['pages'],native['pages'],strict=True),1):
            x,y=glyphs(l['text']),glyphs(r['raw_text'])
            diff=(Counter(x)-Counter(y)).total()+(Counter(y)-Counter(x)).total()
            pages.append([n,len(x),len(y),x==y,diff])
        rows=headings(i);refs=doc['sections']
        issues,summary=compare(refs,rows)
        mutations={}
        for k in ['anchor','title','strip']:
            wrong=[dict(x)for x in rows]
            if k=='anchor':wrong[0]['page']+=1
            if k=='title':wrong[0]['heading_lines']=['无关标题']
            if k=='strip':wrong.pop()
            mutations[k]=len(compare(refs,wrong)[0])>len(issues)
        write(JOB/'clause-audit'/(i+'.json'),dict(pages=pages,sections=summary,issues=issues,mutations=mutations))
        out.append(dict(id=i,pages=len(pages),identical_text=sum(t[3]for t in pages),same_characters=sum(t[4]==0 for t in pages),sections=len(summary),issues=len(issues),mutations=mutations))
        if issues:print(i,len(issues),str(issues[:2])[:180])
    print(sum(r['sections'] for r in out),sum(r['issues']for r in out),sum(r['identical_text']for r in out),sum(r['same_characters']for r in out))
    write(JOB/'terms-result.json',out)
if __name__=='__main__':run()
