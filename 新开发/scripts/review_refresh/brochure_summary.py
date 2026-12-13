"""Summarize receipts after the rebuild, without loading snapshots."""
from collections import Counter
import sys

sys.dont_write_bytecode = True
from brochure import OUT, HAND, PIN, ROOT, read, sha, require, dump, summarize


def signed_count(receipt):
    return sum(sum(region['amounts'] for region in table['regions']) for table in receipt['tables'])


def main():
    manifest = HAND/'manifest.json'
    require(sha(manifest.read_bytes())==PIN, 'manifest drift')
    totals,trial,states = Counter(),Counter(),Counter()
    rows=[]
    products=[]
    sample=read(OUT/'uncached_sample.json') if (OUT/'uncached_sample.json').exists() else {}
    for product in read(manifest)['products']:
        pid=product['product_id']
        path=OUT/f'{pid}.json'
        r=read(path)
        n=Counter(r['counts'])
        require(signed_count(r)==n['amounts']==product['counts'].get('source_numbers',product['counts'].get('amounts')),pid)
        require(sha((OUT/f'{pid}.map.json.gz').read_bytes())==r['map_sha256'] and
                sha((ROOT/r['source']['merged_file']).read_bytes())==product['merged_sha256'],pid)
        if str(pid) in sample:
            require([t['candidate_trial']['after'] for t in r['tables']]==[t['after'] for t in sample[str(pid)]],
                    f'uncached replay mismatch #{pid}')
        checks=Counter()
        for table in r['tables']:
            require(table['test']['original_match'] and table['test']['double_rejected'],pid)
            attempt=table['candidate_trial']
            before,after=attempt['before'],attempt['after']
            checks.update(after.get('counts',{}))
            checks['cases']+=1
            checks['match']+=int(after.get('match',False))
            if 'amounts_sha256' in before:
                checks['replayed']+=1
                key='money_sha256' if 'money_sha256' in before else 'amounts_sha256'
                checks['same_runtime']+=int(before[key]==after.get(key))
            if 'double' in attempt:
                require(not attempt['double']['match'] and not attempt['double']['counts'].get('attached'),pid)
                checks['double']+=1
            if 'match' in before and not before['match'] and after.get('match'):
                checks['restored']+=1
        r['trial_totals']=dict(checks)
        summarize(r)
        r['trial_followup']=[]
        if checks['over_one']:
            r['trial_followup'].append(f"引擎与披露金额相差超过 1 元共 {checks['over_one']} 格，另核精度、公式及展示补充。")
        if checks['gap']:
            r['trial_followup'].append(f"计算层缺 {checks['gap']} 个结果，保留已披露原格，未推算缺项。")
        for table in r['tables']:
            result=table['candidate_trial']['after']
            reason=result.get('direct_addition_reason') or (result.get('premium_status') or {}).get('reason')
            if reason:
                r['trial_followup'].append(f"{table['case_id']} 计算层返回 {reason}。")
        if checks['match']<checks['cases']:
            r['summary']+=f"候选同案命中 {checks['match']}/{checks['cases']}，详见 issues。"
        totals.update(n)
        trial.update(checks)
        states[r['status']]+=1
        rows.append(f"|[{pid}]({pid}.json)|{r['previous_issue']}|{n['amounts']}|{n['relocated_cells']}|"
                    f"{checks['match']}/{checks['cases']}|{checks['attached']}|{checks['gap']}|{checks['over_one']}|"
                    f"{r['independent_mapping']}|")
        dump(path,r)
        products.append({k:r[k] for k in ('pid','status','summary','counts','issues','limits','trial_totals','trial_followup','independent_mapping')})
    require(len(rows)==31 and totals['amounts']==9578,dict(totals))
    integration=read(OUT/'integration.json') if (OUT/'integration.json').exists() else None
    summary=dict(manifest=PIN,counts=dict(totals),states=dict(states),trials=dict(trial),products=products,
                 integration=integration,
                 uncached_equivalence=list(sample),scope='单独替换说明书表格。旧快照数值资产、引文、公式不变。候选 _calculate，不含前端补充展示。')
    dump(OUT/'summary.json',summary)
    report=f"""# 说明书演示表离线重建

release-03 的 {totals['tables']} 张登记表对应最新 {totals['regions']} 段表区和 {totals['columns']} 个叶列。
原 {totals['same_amounts']} 个披露金额逐格相同，补回 {totals['added_amounts']} 个，共 {totals['amounts']} 个。
另核对 {totals['axes']} 个年龄或年度轴格和 {totals['markers']} 个非金额标记。重定位 {totals['relocated_cells']} 格，含轴。
物理位置按页、表号、从零开始的行列索引记录，rows 右端不含。图表给出原图见证和 OCR 坐标样本。
逐款 JSON 保存新旧表区、案例、条件、表头、列键、计算绑定、原件及参照摘要，map.json.gz 保存可执行映射及全部原格。

## 影响及协同

- 旧布局 27 款待核中，24 款已有独立映射覆盖全部案例及金额。#317 案例一漏登第 5 页续行，按第 4 页父表与独立参照恢复第 75 年、105 岁，年交 0、累计 300000、身故及现价各 1225720，均与计算值相同。#162 案例三、#262 案例一的趸交匹配年数按引擎约定从 1 改为 0，仅用于原表匹配。三案另用翻倍输入验证不串用原格。
- #17 的投保年龄 35 岁与购买交清保额已由旧登记锁定，补齐 10 列原本为空的表头引用。#217 按 45 岁投保，70、90 岁为事件年龄，主附保额分别 600000 和 300000。
- #214 两例分别为 45 岁女、50 岁男，#220 为 50 岁女。校正图表纵轴边界后披露值不变，修正 14 个保证列的情景标记。#215 第 7 页从单行表头换到两行表头，原格行区间从 [1,20) 迁至 [2,21)，由最新 OCR 证据定位。#264、#411 按保证表头及零给付绑定校正 13 个列类别，#163、#167 按原表合并 20 个年度／年龄轴表头。
- #264 案例一的终身期间有独立合同绑定。案例二的基本保额 441300 已由年交 100000 复算，但原数值角色报 numeric_role_axis_missing:payment_mode。#162 案例三仍报 premium_unavailable。#167 案例一首年现金价值原格 40208，原始计算 40193。三项需结合数字侧及最终显示层复核。

## 复验范围

复用冻结参照，未重新盲审。所有表执行同条件原格回读和金额翻倍隔离检查。
对旧发布快照只更换本分工表格，以候选应用及固定引擎执行同案 _calculate。
同案命中 {trial['match']}/{trial['cases']}，其中恢复 {trial['restored']} 张。对映射有变化的表逐表执行新旧对照，
计算结果金额及状态摘要相同 {trial['same_runtime']}/{trial['replayed']}。只计计算列的金额与状态，原格证据挂接变化另列。
公式、数值资产、引文和显示层补充由其他工作流复验。本报告的缺项及差异是候选引擎原始结果，不能直接认定为用户看到的试算错误。

|产品|旧布局首要问题|披露金额|迁移格|同案命中|挂接原金额|计算缺项|偏差超1元|旧登记判断|
|---|---|---:|---:|---:|---:|---:|---:|---|
""" + '\n'.join(rows)+f"""

等值 {trial['equal']}，非零偏差不超过 1 元 {trial['within_one']}，偏差超过 1 元 {trial['over_one']}，
原格展示 {trial['published']}，计算缺项 {trial['gap']}，计算域外 {trial['outside']}。以上按披露金额逐格分组，
1 元仅作差异分组，无取整授权。原格展示和挂接原金额均不证明公式可独立复算。
各款已知限制保存在 limits 与 retained_pending，沿用 #162、#167 的井号缺失及 #217、#265、#363 的条件限制。

## 复跑

在 新开发 目录依次运行以下命令。省略 --fast 可不使用 replay_run 的单产品数值索引。
仅需生成映射及原格回读时可不加 --test，此时只运行第一条命令。第二条依赖另外两组映射文件。

```powershell
.venv-python/Scripts/python.exe -X utf8 scripts/review_refresh/brochure.py --test --fast
.venv-python/Scripts/python.exe -X utf8 scripts/review_refresh/brochure_verify.py
.venv-python/Scripts/python.exe -X utf8 scripts/review_refresh/brochure_summary.py
```
"""
    if integration:
        missing=[(q['pid'],s['name']) for q in integration['products'] for s in q['unavailable_auxiliary_layouts']]
        report+=f"""
## 联合结构验收

brochure_verify.py 依赖 numeric、evidence 的映射文件。按 numeric、brochure、evidence 顺序在内存应用，
登记结构校验通过 {len(integration['products'])} 款，最新说明书逐格回读 {integration['total_cells']} 格，
完整引擎重投影与原格数组一致 {integration['full_reprojection']} 款。缺少相同摘要的辅助布局有 {missing}。
详见 [联合校验回执](integration.json)。
"""
    (OUT/'README.md').write_text(report,encoding='utf8')
    print(dict(states),dict(totals),dict(trial))


if __name__=='__main__':
    main()

