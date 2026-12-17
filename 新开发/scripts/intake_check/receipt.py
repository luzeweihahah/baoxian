"""Small release-independent acceptance ledger for humans and machines."""
from hashlib import sha256
import json
from pathlib import Path


def load(p):
    return json.loads(p.read_bytes())


def sha(p):
    return sha256(p.read_bytes()).hexdigest()


def check_archive(root, expected):
    """Trace each original readback to the source grid, separate from arithmetic assertions."""
    dev = root.parents[1]
    materials = dev/'verified-materials/batch50-20261212'
    pid = expected['product']
    candidate = load(root/'preview/intake.json')
    entry = load(root/f'preview/data/{pid}.json')
    rows = load(root/'preview/data/catalog.json')
    if [r for r in rows if r['id']==pid] != [candidate['entry']]:
        raise ValueError('目录身份不一致')
    docs = next(p['documents'] for p in load(materials/'catalog.json')['products'] if p['id']==pid)
    for doc in docs.values():
        if sha(root/f"preview/originals/{doc['id']}.pdf")!=doc['sha256']:
            raise ValueError(f"PDF {doc['id']} 与原件不一致")
    layout=load(materials/docs['prospectus']['layout'])
    tables={t['table_id']:t for t in layout['tables']}
    seen=set()
    for scenario in entry['scenarios']:
        for table in scenario['tables']:
            for row in table['rows']:
                for cell in row['cells']:
                    original=cell.get('original') or {}
                    pos=original.get('location') or {}
                    key=pos.get('table_id')
                    if key not in tables:
                        continue
                    i,j=pos['row'],pos['column']
                    grid=tables[key]['grid'][i][j]
                    if not isinstance(grid,list) or grid[0]!=original.get('raw') or pos['page']!=tables[key]['page']:
                        raise ValueError(f'原文不符 {key} row={i} col={j}')
                    seen.add((key,i,j))
    if len(seen)!=expected['original']:
        raise ValueError(f"实际原格来源 {len(seen)} 与预期 {expected['original']} 不一致")
    return dict(product=entry['name'],documents=len(docs),archive_cases=len(entry['scenarios']),
                source_tables=len({s[0] for s in seen}),distinct_source_cells=len(seen))


def report(root,result):
    out=root/'independent'
    link=f"[打开演示]({result['preview']}&mode=archive)" if result.get('preview') else '仅离线核验'
    source=result['source']
    rows=[f"# {source['product']} · 隔离验收", '', link,
          f"本机预览目录 {result['catalog']} 款。该候选未切换至正式服务。",
          f"原件 {source['documents']} 份，说明书 {source['source_tables']} 张表，"
          f"{source['distinct_source_cells']} 个原格按页、行列和原文核对。首表 {result['main']} 年。",
          '', '| 检查组 | 试算次数 | 年度行数 | 展示格数 | 预期缺项 |',
          '|---|---:|---:|---:|---:|']
    names={'disclosed_only':'只用披露年度','curve':'曲线情景','rate_rows':'逐费率行','changes':'变额及反算'}
    for t in result['trials']:
        rows.append(f"| {names.get(t['test'],t['test'])} | {t['trials']} | {t['rows']} | {t['cells']} | {t.get('expected_gaps',0)} |")
    rows.extend(['',f"拒绝 {result['invalid']} 组无效请求。未发现非预期缺项或超出比较口径的差异。"])
    extra=load(out/'source.json')
    if 'disclosed_inputs' in extra:
        rows.extend(['',f"原表中 {extra['disclosed_inputs']} 格是直接读取的输入，另 {extra['compared_formula_cells']} 格独立复算。"
                     "仅披露模式保留缺年。曲线试算按已披露参考数据检查演示方法，无法据此推断未来实际红利。"])
    if 'usage' in result:
        rows+=['','| 计量范围 | 输入 | 其中命中缓存 | 生成 | 总量 | 未缓存输入加生成 |','|---|---:|---:|---:|---:|---:|']
        for file,name in [('worker-usage','Worker 完成'),('coordinator-at-acceptance','协调至验收')]:
            info=load(out/f'{file}.json')
            fields=('input_tokens','cached_input_tokens','output_tokens','total_tokens','uncached_input_plus_output')
            rows.append('| '+name+' | '+' | '.join(f'{info[k]:,}' for k in fields)+' |')
        rows.extend(['','协调侧按发起任务的轮次统计至验收截点，不含此后的回复。缓存是输入的子集。不同任务复杂度不同，数据用于对照，不折算费用。'])
    rows.extend(['',f"快照 SHA-256 为 `{result['snapshot']}`。",
                 '', '[逐阶段用时与结果](run.json) · [独立核对](acceptance.json) · [原件基准](source.json) · [构建记录](../report.md)'])
    (out/'验收报告.md').write_text('\n'.join(rows)+'\n',encoding='utf-8')
