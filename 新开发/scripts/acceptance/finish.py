"""Final readback. Any issue blocks the affected assurance level, never promotes to production."""
from support import *
sys.path.insert(0,str(DEV/'skills/insurance-intake-audit/scripts'))
from pin import verify
from copy import deepcopy
import keycheck
from join import rate_measure,cash_measure
PINS={'cash':'d61749f57dabe9688225b6534a563ed02278452bc2ed5c681e895a3f5ceb4270','rate':'bc1e25e5de17f4d8bb72616ac8560475b8eb7a570ab7baada42133c334e8576b','text':'e07d16d79a1a658c5043cbdd00d1f88d5bd7be80cb20b4ce086dd1c69a4cc68f','logic':'4bebacd7591d4f0eaae926218445c63d1f72e20b11120d7b39b6f0ddebb64852'}
def ids(data):
    items={r['id']:r for r in data}
    check(set(items)==set(IDS) and len(data)==len(IDS),'inventory')
    return items
def run():
    candidate_pin='4f9383fc5dd53fcade6eed9fff628c6fabc33255f3d76cc73c256b032aa91241'
    revision_pin='c1ecf50cf4a71bcf6954e4db41757b8c17103e78b3577a647b6b39b2b9882b0f'
    verify(JOB/'candidates',JOB/'pins/candidate-v1.json',candidate_pin)
    verify(JOB/'rate-revision',JOB/'pins/revised-rate.json',revision_pin)
    for k,h in PINS.items():
        d=JOB/('blind-'+k)
        check(sha(d/'manifest.json')==h,'invalid '+k)
        m=read(d/'manifest.json')
        for f,h in m['files'].items():
            check(sha(d/f)==(h if isinstance(h,str)else h['sha256']),f)
    for (i,k),h in SOURCES.items():check(sha(ORIG/i/(k+'.pdf'))==h,(i,k))
    check(len(SOURCES)==196,'source scope')
    bind=ids(read(JOB/'bindings.json'))
    clauses=ids(read(JOB/'terms-result.json'))
    rule=ids(read(JOB/'logic-result.json'))
    brochures=ids(read(JOB/'brochure-result.json'))
    src=ids(read(SRC/'audit.json')['products'])
    excel=read(JOB/'excel/summary.json');book=ids([r for r in excel['workbooks']if not r['duplicate']])
    xr=read(JOB/'excel/readback.json')
    check(xr['summary']==sha(JOB/'excel/summary.json') and xr['totals']==excel['totals'],'score changed')
    for b in excel['workbooks']:check(sha(JOB/'excel'/b['detail'])==b['detail_sha256'],b['detail'])
    unresolved=read(JOB/'blind-rate/manifest.json')['unresolved']
    numerical=Counter()
    control=Counter()
    report=[]
    critical=[]
    for i in IDS:
        notes=[];alerts=[]
        check(bind[i]['name_match'] and all(bind[i]['attachments'].values()),i)
        d=read(JOB/f'blind-cash/{i}.metadata.json')
        for text in d['unresolved']:
            if d['bases']['main']['amount'] is None:
                if '现价原件未明示计价基数和对象' not in notes:notes.append('现价原件未明示计价基数和对象')
            else:alerts.append(text+' 已核对协会同版详情页附件链接和原件摘要。')
        for u in unresolved:
            if i==u['id']:
                first=u['issues'][0]
                if first['field']=='age_axis':
                    cross=read(JOB/f'excel/{i}-age-column.json')
                    check(cross['rate']==cross['excel'] and not cross['issues'],'age axis')
                    alerts.append('费率表首列未印年龄标题。同版条款明确满期给付等于基本保额，Excel 投保年龄列与费率表的 660 个满期给付全部一致。')
                else:notes.append(first['reason'])
        ci=clauses[i];bi=brochures[i];li=rule[i]
        check(ci['issues']==0 and all(ci['mutations'].values()) and ci['pages']==ci['same_characters'],i)
        check(bi['status']=='pass' and all(bi['controls'].values()),i)
        check(li['mismatch']==0 and read(JOB/f'logic-audit/{i}.json')['mutated_amount_rejected'],i)
        control['terms']+=len(ci['mutations'])
        control['logic']+=1
        control['brochure']+=len(bi['controls'])
        if li['review']:notes.append('等待期末日或零时交界待核')
        if src[i]['nominal']:alerts.append('Excel 口径仅核对原值')
        if book[i]['counts'].get('missing_pdf'):alerts.append('Excel 有超出原件披露范围的键')
        if book[i]['counts'].get('pdf_only_nonzero'):alerts.append('原件有趸交部分，参考工作簿无对应金额表')
        for k in ('terms','rate','brochure'):
            z=read(cand(i)/(k+'.parse.json'))
            check(z['same_layout'] and z['source']==SOURCES[i,k] and sha(cand(i)/(k+'.layout.json.gz'))==z['candidate'],(i,k))
        accepted={}
        for tag,k in [('cash','cash'),('rate-v2','rate')]:
            chk=read(JOB/f'diff/{tag}/{i}.json')
            loc=cand(i) if k=='cash' else JOB/'rate-revision'/i
            check(chk['candidate']==sha(loc/(k+'.rows.tsv.gz')) and chk['source']==SOURCES[i,k] and
                  chk['independent']==sha(JOB/f'blind-{k}/{i}.rows.tsv.gz'),(i,k))
            check(chk['key_pass'] and chk['controls']['original'] and all(chk['controls'].values()),(i,k))
            control[k]+=len(chk['controls'])-1
            # Modify genuine units without touching other dimensions. Only use an available positive control.
            m=read(loc/(k+'.metadata.json'))
            if chk['measure_pass']:
                bad=deepcopy(m)
                if k=='cash':
                    bad['unit']={u:v*10 for u,v in m['unit'].items()}
                    changed=cash_measure(i,bad,d)
                else:
                    for segment in bad['segments']:segment['basis']=['999999']
                    changed=rate_measure(bad,read(JOB/f'blind-rate/{i}.details.json'))
                check(changed and all(not a['ok']for a in changed),'false unit accepted')
                control[k+'_unit']+=1
            else:check(notes,(i,k,'unknown measurement not reported'))
            numerical[k]+=chk['numbers']['equal']
            numerical[k+'_nonamount']+=chk['other_slots'].get('equal',0)
            accepted[k]=dict(amounts=chk['numbers']['equal'],other=chk['other_slots'].get('equal',0),
                            unit=chk['measure_pass'],pin=chk['candidate'])
        scenario=read(JOB/f'cross-doc/{i}.json')
        cash_status=Counter(z['status']for t in scenario for z in t['cash'])
        if cash_status['diff']:notes.append('说明书复算按展示保额取整后有 1 元差异')
        if cash_status['unavailable']:alerts.append('仅按每千元保费假设试算，无定论')
        reference=read(JOB/f'blind-text/{i}.brochure.json')
        table_cnt=len(reference['tables'])
        amounts=sum(len(t['rows'])for t in reference['tables'])
        ratio=book[i]['counts']
        report.append(dict(id=i,name=bind[i]['product'],pdf=accepted,excel=ratio,nominal=src[i]['nominal'],terms=ci,
                           logic=li,brochure=bi['counts'],segments=table_cnt,rows=amounts,source_type=src[i]['brochure']['mode'],
                           cross_document=cash_status,review=notes,qualifications=alerts,formal_release=False))
        if notes:critical.append(i)
    check(numerical==Counter(cash=2038781,cash_nonamount=593266,rate=144017,rate_nonamount=49737),'volume')
    result=dict(scope='isolated-pdf-acceptance',publication=False,inputs=sha(ORIG/'sources.json'),pins=PINS,
                candidate_sha256=candidate_pin,rate_revision_sha256=revision_pin,refs=excel['totals'],counts=numerical,control_tests=control,
                open_items=critical,products=report)
    write(JOB/'acceptance.json',result)
    print(numerical,control,critical)
if __name__=='__main__':run()

