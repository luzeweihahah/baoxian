"""Consolidate the offline review. No application startup or network calls."""
from collections import Counter
import csv
from pathlib import Path

import pin
from replay_run import read, save, sha

HERE = Path(__file__).resolve().parent
RR = pin.OUT.parent
FINAL = RR / 'candidate-final'
RUN = RR / 'replay-final'
COMPARE = RUN / 'replacement'

# Review decisions for this particular edition. These never feed the calculation.
CALC = {162, 167, 264, 315, 415}
BIND = {17, 20, 214, 215, 220, 262, 317, 411}
NOTES = {
    16: '三个表区共用同一案例。年领与抵交分开，期满抵交余额无依据时单列。',
    17: '旧登记已锁定女35岁、5年交。重接10列表头、公式树及增额身故的年龄和交费年数。第11年以后分开披露与估算。',
    20: '按实际执行计划对齐三条旧树定义。年度和累计增额分别取值，增额身故与基础身故合并。',
    23: '分开第7页累息和第9至10页交清说明。趸交共用表头的修复归入开发版变化。',
    112: '90格重定位。按年龄过滤一次性交清、3年交、5年交，保障期独立判断。',
    114: '找回第9页系数布局原字节。449值及83空复核，两表通过。超登记主附组合不放开。',
    115: '只核实已登记的两组附险数值，联动主险后分别计算，不外推其他组合。',
    122: '六段年领示例共378格重定位。其他领取频率不套用。',
    162: '第6页案例三保至105岁。趸交次数1改0，去掉无依据的空年数条件，首表301处缺项补齐。原表80个井号仍保留。',
    163: '年度末和年龄按原件复合表头展示。第七案第8年现价差1元保留。',
    164: '38处非金额符号原样保留。披露金额中有1格差1元。',
    165: '41处短横线保留，补条款第2至3页依据。航空和轨道交通额外给付独立。',
    167: '8例共11段。年金和满期金交叉核定整数基本保额，重算952格。变额不沿用进位。两处104年井号保留。',
    213: '133格重定位。按生存金、满期和身故的给付时点分别核对。',
    214: '两张图片分别按女45岁和男50岁定位，10列保证情景改正。第二案改用第9页累计红利表注。',
    215: '第7页两层表头，304格下移一行。累计保费引用改为条款第2页。1.75%仅用于保证生存给付。',
    217: '45岁投保，70岁和90岁为事件年龄。缺同条件主险身故与现价，生命尊严金存档缺40格，变额缺60格。',
    220: '女50岁图片案例，4列保证情景改正。19个披露年度和其余估算年度分开。',
    262: '案例一趸交匹配年数1改0，恢复原格命中。终身无固定到期年，105岁是资料展示范围。',
    264: '两表8列保证属性改正，第二案增额补显式年交轴。仅披露模式恢复16年96格，另外49年只作估算。',
    265: '第11至17年无逐年现金，保留累计和增额适用限制。披露金额有8格差1元。',
    268: '保至25与30岁的教育金条件分开，不按另一方案补给付。',
    315: '现价第85页续表漏54格。女73至78岁、3年交保10年，12次试算均补齐。',
    316: '六年示例的年度、条件和给付沿既有独立映射核对。',
    317: '首案第5页续行漏登。补第75年105岁四格，保费0、累计300000、身故和现价各1225720。原计算已覆盖。',
    360: '第5页两行表头使数据整体下移。限已登记起领条件，交清第66年仍缺购买净费率，影响3格。',
    363: '交通责任单列。交清对照仍受缴费与现金缺年限制，不以估算证明未披露给付。',
    364: '第5页双层表头重定位。只核基本责任，未将1.2倍用于无该条件的方案。',
    411: '第4页5个保证零给付列从非保证类别改为保证类别。六年示例金额不变。',
    412: '固定现金与增额分开比较，六年原情景的换算与整数显示分别保留。',
    415: '交至18岁续页补631格。第18年身故原件100398元，普通算法100000元。可能影响金额的年度保留待核。',
}


def product(row, manifest, stats):
    pid = row['id']
    b, e, n, d = [read(RR / f'{group}/{pid}.json') for group in ('brochure', 'evidence', 'numeric', 'disclosed')]
    rev = manifest['products'][str(pid)]
    run = read(COMPARE/f'{pid}.json')
    stamp = read(RUN/f'candidate/{pid}.json.gz')['stamp']
    for name, digest in stamp['candidate_hooks'].items():
        if name.endswith('.py'):
            assert sha(HERE/name) == digest, (pid, name)
    assert 'death415.py' in stamp['candidate_hooks']
    assert sha(FINAL/f'published/{pid}.json.gz') == rev['candidate_sha256'] == d['snapshot'] == stamp['sources'][str(pid)]
    assert rev['merged_brochure'] == d['layout_sha256'] and rev['full_projection']
    assert rev['source_cells'] == b['counts']['cells'] and sum(d['counts'].values()) == b['counts']['amounts']
    assert all(sha(RR/f)==h for f,h in rev['mapping_sha256'].items())
    arch = read(FINAL/f'review-current/{pid}.stats.json')
    assert arch['candidate_sha256'] == rev['candidate_sha256']
    pages = sorted({r['after']['page'] for t in b['tables'] for r in t['regions']})
    edits = [dict(table=t['table_key'], case=t['case_id'], **edit) for t in b['tables'] for edit in t['edits']]
    pending = [dict(case=x['case'],table=x['table'], **m) for x in d['tables'] for m in x['differences']]
    wires = {s: f'{s}/{pid}.json' for s in ('brochure', 'numeric', 'evidence', 'disclosed')}
    wires.update(replay=f'replay-final/replacement/{pid}.json', inputs=f'replay-final/inputs/{pid}.json',
                 difference=f'replay-final/replacement/{pid}.diff.json.gz',
                 archive=f'candidate-final/review-current/{pid}.stats.json')
    assert all((RR/f).is_file() for f in wires.values())
    effects = [dict(tags=x['tags'], before=x['current']['state'], after=x['candidate']['state'],
                    counts=x['source'].get('counts', {})) for x in run['cases']
               if any(x['source'].get('counts',{}).get(k) for k in ('amount','removed','added','new_output','lost_output'))]
    grade = '重大·计算' if pid in CALC else '重大·绑定' if pid in BIND else '一般·重定位'
    return dict(id=pid, product=row['name'], grade=grade, result=NOTES[pid], action='已隔离重接并复验',
                base_release=rev['base_receipt']['release_id'], base_registration=rev['base_receipt']['id'],
                candidate_sha256=rev['candidate_sha256'], original_snapshot_sha256=rev['original_snapshot_sha256'],
                registration=[rev['prior_registration'], rev['candidate_registration']],
                brochure_id=e['sources']['brochure']['document_id'], pages=pages, edits=edits,
                previous_issue=b['previous_issue'], previous_mapping=b['independent_mapping'],
                brochure=b['summary'], notes=e['impact'], numeric=n['summary'], numeric_status=n['status'],
                numeric_stats=stats[pid], linked_profiles=rev.get('profiles',{}),
                exposure=d['counts'], displayed_origin=d['origins'], differences=pending,
                archive_count=len(arch['scenarios']), first_gaps=sum(x['after']['main'] for x in arch['scenarios']),
                table_gaps=sum(x['after']['all'] for x in arch['scenarios']),
                requests=row['requests'], outcomes=row['stages']['candidate'], effects=effects, changes=row['diff'],
                evidence=wires)


def main():
    if not __debug__:
        raise RuntimeError('Run with assertions enabled')
    pin.freeze()
    manifest = read(FINAL/'comparison.json')
    tests = read(COMPARE/'summary.json')
    archive = read(FINAL/'archive-review.json')
    numeric = read(RR/'numeric/summary.json')
    numbers = {x['pid']:x['stats'] for x in numeric['products']}
    source = read(RR/'disclosed/summary.json')
    methods = read(RUN/'method-audit.json')
    method_count = methods['counts']
    for method in methods['methods']:
        assert method['snapshot'] == manifest['products'][str(method['product'])]['candidate_sha256']
    open_methods = {(r['product'],r['method']) for r in methods['methods'] if r.get('probe_gaps',r['gaps'])}
    assert open_methods == {(360,'paid_up'),(415,'cash'),(415,'accumulate')}
    axis = read(RR/'fix167/comparison.json')
    formula = read(RR/'evidence/summary.json')['tests']
    totals = tests['summary']
    both = tests['archive_and_double']['candidate']
    amounts = source['counts']
    saved = archive['totals']
    count = manifest['totals']
    controls = tests['diff']['app']
    changes = tests['diff']['source']
    assert manifest['pins'] == sha(pin.OUT/'pins.json')
    assert all(sha(FINAL/'review-current'/p) == h for p,h in archive['files'].items())
    assert totals['seal_checks']==totals['checks_run']==62 and totals['review_matches']==totals['archives']==80
    assert count['full_projection'] == 31 and count['table_count'] == source['tables'] == 69
    assert both['state_tables'] == 160 and saved['originals']==124
    assert axis['after_equal']==952 and axis['variant_cells_unchanged']==41580
    assert sum(amounts.values()) == 9578
    assert read(RR/'coeff114/114.json')['cell_audit']['counts']=={'value':449,'blank':83}
    restore = {p:read(RR/f'continuation/{p}-final.json')['counts'] for p in (315,415)}
    assert sum(r['cash_checked'] for r in restore.values()) == 1436
    assert sum(r['restored_amounts'] for r in restore.values()) == numeric['totals']['restored']*2
    assert all(r['requests']==r['all_columns_available'] for r in restore.values())
    assert {r['id'] for r in tests['products']} == set(NOTES)
    data = [product(row,manifest,numbers) for row in tests['products']]
    distribution = Counter(x['grade'] for x in data)
    gaps = {x['id']:x['first_gaps'] for x in data if x['first_gaps']}
    assert gaps == {217:40,415:2}, gaps
    # All B-to-C losses must be explained by the decision on the ambiguous death column.
    assert all(not row['changes']['source'].get('amount_lost') for row in data if row['id']!=415)
    assert all(not row['changes']['source'].get('amount_to_amount') for row in data if row['id']!=167)
    assert not changes.get('lost_output')
    results = dict(active=manifest['base'],candidate='candidate-final',mode='isolated_overlay',
                   updated_production=False,manifest=sha(FINAL/'comparison.json'),pins=manifest['pins'],
                   handoff=manifest['handoff'],distribution=distribution,control=totals,
                   archive=saved,amounts=amounts,origin=source['origins'],probes=tests['stages']['candidate'],
                   changes=changes,control_changes=controls,restored=restore,methods=method_count,products=data)
    save(RR/'impact.json',results)
    with (RR/'31款逐款核对.csv').open('w',encoding='utf-8-sig',newline='') as out:
        writer=csv.writer(out)
        writer.writerow(['编号','名称','影响','进度','工作区基线发布号','原登记号','说明书ID','页','旧布局提示',
            '旧映射情况','处理与剩余限制','原格相符','相差1元内','差额超1元','待核或未展示','存档场景数','首表缺格',
            '唯一请求数','数值状态','数值说明','文字依据','新登记内容SHA256','原快照SHA256','新快照SHA256','明细'])
        for x in data:
            c=x['exposure']
            writer.writerow([x['id'],x['product'],x['grade'],x['action'],x['base_release'],x['base_registration'],
                x['brochure_id'],'、'.join(map(str,x['pages'])),x['previous_issue'],x['previous_mapping'],x['result'],
                c['equal'],c.get('within_one',0),c.get('over_one',0),c.get('unavailable',0)+c.get('not_shown',0),
                x['archive_count'],x['first_gaps'],x['requests'],x['numeric_status'],x['numeric'],x['notes'],
                x['registration'][1],x['original_snapshot_sha256'],x['candidate_sha256'],x['evidence']['replay']])
    states = tests['stages']['candidate']
    out = f"""# 31 款利益演示换版与影响评估

2026-12-12 · 本机隔离复验 · 线上指针仍为 **{manifest['base']['release']}**

31 款均已重建登记和存档，覆盖 {count['table_count']} 张说明书登记表、{count['rows']:,} 行、{count['source_cells']:,} 格。原发布、隔离库、原 50 款资料和 Hermes 均未改动。候选沿用旧发布和登记编号做查找，单独以新快照摘要标识，不构成正式发布。不得只复制快照，复跑须同时加载候选的选格和展示逻辑。

[逐款 CSV](31款逐款核对.csv) · [逐款差异、索引和摘要](impact.json) · [来源与快照记录](candidate-final/comparison.json) · [存档清单](candidate-final/archive-review.json) · [业务逐案对照](replay-final/replacement/README.md)

## 可以看到的变化

- **{saved['scenarios']} 个存档场景均出表，{saved['no_main_gap']} 个首表无缺项**。更新后共 {saved['tables']} 张表。#217 主险数据不足，原场景第 11 年起缺 40 格。#415 女 4 岁、8 年交的第 13、14 年身故金新增 2 格待核。保留计算旁证和原件。所有场景发布原件共 {saved['originals']} 份已核摘要。
- **原额和双倍金额共 {both['state_tables']} 次均出表**，覆盖 {both['tables']} 表、{both['cells']:,} 个位置。存在缺格不影响其他列。此组与 80 个存档重叠，未按新增产品重复计数。
- **[红利领取方式](replay-final/method-audit.json)**。{method_count['products']} 款分红产品的 {method_count['pairs']} 组方式都能出表。不额外指定累息率时 {method_count['complete_without_input']} 组无缺项。给缺少利率的 {method_count['rate_probes']} 组另填 2% 测试假设后，{method_count['complete_with_input']} 组无缺项。#360 交清还缺 3 格，#415 现金与累息各缺 2 格身故金。2% 不作为产品默认值。
- **说明书同条件核对**。按表、案例、年度、列及原件坐标定位 9,578 个金额，{amounts['equal']:,} 格与展示值相等，{amounts.get('within_one',0)} 格相差 1 元以内，{amounts.get('unavailable',0)} 格保留待核。按原件精度对齐，1 元差保留差值。{source['extra']} 个匹配请求补齐了原存档省略的条件。
- **来源口径**。所比金额中，按计算状态统计 {source['origins'].get('calculated',0):,} 格、有效零 {source['origins'].get('valid_zero',0):,} 格、按来源精度匹配 {source['origins'].get('matched_at_source_precision',0):,} 格、同条件原格展示 {source['origins'].get('original',0):,} 格、估算 {source['origins'].get('estimated',0)} 格。原格展示相符只说明展示正确，估算相符也不能证明保司会实现相应红利。[各表原件与展示核对](disclosed/summary.json)
- **缺项与适用范围**。#162、#167 仍有 80 和 2 个原件井号。#115、#217、#265、#360、#363、#364 保留主附、切片或红利适用限制。这八款只确认已核数值范围。即使存档无缺项，其他投保条件、无估算的直接披露和领取方式也可能缺数据。

## 重接优先级

重大计算 {len(CALC)} 款，涉及给付、选格或资料缺行实际影响试算。重大绑定 {len(BIND)} 款，覆盖保证属性、责任来源、漏年、匹配或公式依赖，可能已有独立执行路径保护。一般重定位 {len(NOTES)-len(CALC)-len(BIND)} 款，保留原有条件边界。三个分组按首要影响互斥，不能据此推断原线上有 {len(CALC|BIND)} 款金额错误。

|重点|定位和原结果|隔离重接和复验|
|---|---|---|
|[#167 养老年金](fix167/README.md)|首案第1年现价 40,193 元，说明书 40,208 元。8 案共 267 格差超 1 元、13 格差 1 元。|按首领和满期交叉确认整数基本保额。首案从 2,362.1262 元换为 2,363 元重新计算，952/952 匹配。8 组双倍保费 41,580 个金额位置不变。未把进位推广到其他条件。|
|[#162 趸交](fixaxis/162.json)|案例三多传空保障年数，43 年首表缺 301 格。|保留原生至龄和首领条件，第6页 112 个披露金额全符。另测变额和保至85岁。|
|[#264 交清增额](fixaxis/264.json)|第二案女40岁5年交，增额角色缺年交轴，直接模式缺 390 格。|补真实年交坐标后恢复 16 年 96 格。其余 49 年缺 294 格，曲线模式可估算。第1年 749 × 1009 ÷ 1000 显示 756 元。|
|[#315 末页](continuation/315-final.json)|现价第85页女73至78岁3年交保10年，12次有表但都缺值。|补 54 格，按两档保费核实新金额 108 个。|
|[#415 续页](continuation/415-final.json)|交至18岁，28组原额及变额共56次，仅4次有表且不全。|补 631 格，1,262 个新金额核实。该组56次均无缺项。下行是另外的身故时点问题。|
|[#415 身故时点](death415/README.md)|说明书1432第4页男0岁第18年，实交100,000元，现价85,470元，次日生存金14,928元。普通算法取大得100,000元，原件100,398元。|加回次日给付可解释398元，但不同规则都符合15个披露年度，在395个成长金年度点上结果不同。保留待核。区分两种规则可核男0岁趸交1,000元第5年的身故金。|
|[#317 续行](brochure/317.json)|案例一第5页第75年105岁漏登。|原表补4格，身故和现价各1,225,720元，已有计算值不变。|
|保证性质和原案|#214、#220 图片合计14个保证情景标错，#264、#411 合计13列保证类别不准。#162与#262的趸交原格匹配次数误用1。|对照原图保证表头和列绑定重接。趸交按原生0匹配，实收一次。#215修复第7页双层表头和条款弱引。|

## 逐款结果

“金额”按说明书原案披露数量统计。首表缺项按存档场景统计。每行可查表区与新旧坐标、现价或费率、公式和逐案输入输出。

|产品|首要影响|说明书页|金额|场景 / 首表缺格|处理与范围|证据|
|---|---|---|---:|---:|---|---|
"""
    for x in data:
        links=' '.join(f'[{label}]({x["evidence"][k]})' for label,k in [('表','brochure'),('数','numeric'),
            ('文','evidence'),('格','disclosed'),('测','replay')])
        pages='、'.join(map(str,x['pages']))
        out+=f"|#{x['id']} {x['product']}|{x['grade']}|{pages}|{sum(x['exposure'].values())}|{x['archive_count']} / {x['first_gaps']}|{x['result']}|{links}|\n"
    out+=f"""
## 对照如何解读

1. **发布版和开发版分别固定**。按照 [基线摘要](baseline/pins.json) 记录同一批原件。发布版运行62个原验收请求，全表摘要62/62。开发版加原快照复现80/80个当前存档。[两版使用旧资料的对照](replay/README.md) 中，趸交等修改恢复 {controls['amount_gained']:,} 个金额位置。#23 去掉一张全部缺值的表。#114 三个组合超附险范围后拒绝。不能归为本次资料更换的效果。
2. **旧资料逐份核实**。原布局27款待核，其中24款的独立登记已确定正确案例和原格。旧9,574个说明书金额无变化，另补4格。共核对72份数值资产，原有可读业务键1,352,279个，未发现同键同单位金额差异，补回685个现价格。覆盖范围外的原件组合未自动开放。[数值明细](numeric/summary.json) 和 [#114 系数回执](coeff114/114.json) 可核对分母、切片、449个系数和83个空位。
3. **重接后实际试算**。31款全部重投影，核对 {formula['official_sources']} 条公式、{formula['annual_adapters']} 个适配、{formula['boundary_probes']} 例边界。相同应用和引擎下，新资料配合本次修复，共 {totals['requests']} 个去重请求，{states['state_tables']} 个出表、{states['state_rejected']} 个拒绝、{states['state_empty']} 个无表。包括故意越界、互斥输入和无原生坐标等测试。详见 [逐案对照](replay-final/replacement/summary.json)。与开发对照按共同坐标比较 {changes['compared']:,} 格，{changes.get('amount_to_amount',0):,} 个已计算金额位置改变，涉及 #167 多张重复表样。新增 {changes.get('amount_gained',0):,} 个金额位置，{changes.get('amount_lost',0)} 个原有金额因 #415 时点存疑转待核。另有 {changes.get('new_output',0)} 个输入恢复出表。位置变化数不能等同于错误数量。
4. **迁移中的缺陷单独留证**。第一次重建只更新登记，旧红利档案未重新派生，导致 [1,710 个金额位置消失](replay/replacement/summary.json)。再生成档案后，#17 的年度初年龄和缴费年数又丢失，存档首表[多出98个缺格](migration-diagnostics/replay-final-replacement-17.json)。最终从登记和已审公式依赖生成场景，原案及变额均恢复。上述两次中间结果不属于线上缺陷。
5. **复跑**。使用 [换版技能](../../skills/insurance-illustration/references/refresh.md) 的隔离流程。逐案输入在 replay-final/inputs，三版结果在同级 release、current、candidate，逐款差异样本在 replacement 下的编号.diff.json.gz。说明书原件从 release-03/originals 按 impact.json 的 brochure_id 定位。中间单项回执形成时间较早，#114、#162、#167、#264 的合并结论以本报告所链的最终回执为准。
"""
    (RR/'31款影响与重接报告.md').write_text(out,encoding='utf-8')
    print(dict(distribution), gaps, amounts, changes.get('amount_lost',0))


if __name__=='__main__':
    main()
