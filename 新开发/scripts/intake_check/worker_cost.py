"""Profile prior worker tool payloads and compare two local read strategies without making model calls."""
import argparse
import gzip
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from uuid import UUID

from worker import brief, inputs, ledger, render
from worker_kit import DEV, Product
from worker_read import path_for


def counter():
    # Use the previously installed local encoder and its local rank file. No network fallback.
    local = DEV / '.runtime/full-illustration-50'
    cache = local / 'token-measurement-cache'
    rank = cache / 'fb374d419588a4632f3f557e76b4b70aebbca790'
    if not rank.is_file():
        raise ValueError('缺少离线 o200k_base 词表，未用字节估计 token')
    from hashlib import sha256
    if sha256(rank.read_bytes()).hexdigest() != '446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d':
        raise ValueError('离线 o200k_base 词表摘要不匹配')
    sys.path.insert(0, str(local / 'token-measurement-deps'))
    os.environ['TIKTOKEN_CACHE_DIR'] = str(cache)
    import tiktoken
    enc = tiktoken.get_encoding('o200k_base')
    return lambda s: len(enc.encode_ordinary(s))


def profile(pr, count):
    """Read only the single assigned worker's accounting receipt and text tool returns. Store no text."""
    info = json.loads((pr.out/'independent/worker-usage.json').read_bytes())
    if not (info['completed'] and info['counters_match'] and info['turns'] == 1):
        raise ValueError('仅分析已完成的单任务 worker')
    thread = str(UUID(info['session']))
    root = Path(os.environ.get('CODEX_HOME', Path.home()/'.codex'))/'sessions'
    path, = root.rglob(f'rollout-*-{thread}.jsonl')
    sizes, prior, ids, repeats = [], set(), set(), 0
    with path.open('rb') as f:
        meta = json.loads(next(f))['payload']
        if meta.get('id') != thread or meta.get('agent_path') != info.get('agent'):
            raise ValueError('任务归属不符')
        for line in f:
            if b'"type":"response_item"' not in line[:100] or b'"type":"custom_tool_call_output"' not in line[:180]:
                continue
            entry = json.loads(line)['payload']
            if entry['call_id'] in ids:
                continue
            ids.add(entry['call_id'])
            output = entry['output']
            text = output if isinstance(output, str) else '\n'.join(
                x['text'] for x in output if x.get('type') == 'input_text')
            lines = text.splitlines()
            sizes.append(count(text))
            repeats += count('\n'.join(s for s in lines if len(s.strip()) > 20 and s in prior))
            prior.update(lines)
    if not sizes:
        raise ValueError('会话没有可计量的工具文本')
    return dict(model_calls=info['model_calls'], actual_uncached_input=info['uncached_input_tokens'],
                actual_output=info['output_tokens'], actual_cached_input=info['cached_input_tokens'],
                textual_custom_tool_returns=len(sizes), payload_tokens=sum(sizes), first_13=sum(sizes[:13]),
                previously_seen_long_lines=repeats,
                largest_returns=sorted(enumerate(sizes, 1), key=lambda x: -x[1])[:5])


def source_selection(pr, reg):
    """The accepted evidence identifies the questions, never the answers. Read and verify each source."""
    by_ref = {}
    rows, blocks = {}, {}
    for ref, source in reg['sources'].items():
        if ref not in ('brochure', 'clause'):
            continue
        layout = pr.layout(ref)
        if pr.sources[ref]['layout_sha256'] != source['layout_sha256']:
            raise ValueError(f'{ref} 需先对齐来源')
        by_ref[ref] = ({b['block_id']: i for i,b in enumerate(layout['blocks'])},
                       {t['table_id']: i for i,t in enumerate(layout['tables'])})
    for name, cite in reg['evidence'].items():
        ref = cite['source_ref']
        if ref not in by_ref:
            raise ValueError('需要独立确定辅助来源，当前样本不适用')
        k = 'b' if ref == 'brochure' else 'c'
        position = cite['reference']
        layout = pr.layout(ref)
        if 'block_id' in position:
            i = by_ref[ref][0][position['block_id']]
            b = layout['blocks'][i]
            text, page = b['raw_text'], b['page_number']
            blocks.setdefault(k, set()).add(i)
        else:
            j = by_ref[ref][1][position['table_id']]
            t = layout['tables'][j]
            row, col = position['row'], position['column']
            text, page = t['grid'][row][col][0], t['page']
            rows.setdefault(f't{k}:{j}', set()).add(row)
        if (text, page) != (cite['quote'], cite['page']):
            raise ValueError(f'{name} 引文或页码不匹配')
    return [key + ':' + ','.join(map(str, sorted(values))) for key,values in (blocks | rows).items()]


def replay(pr, count):
    pkg = json.loads(gzip.decompress((pr.out / f'published/{pr.pid}.json.gz').read_bytes()))
    reg = pkg['snapshot']['full_illustration_registration']['registration']
    source = source_selection(pr,reg)
    # Same target references and API questions. Full-file control deliberately excludes JSON geometry.
    api = {'live':'options,run_trial,finish_trial', 'api.full_illustration_contract':'IllustrationRegistration,Table,Column,Binding',
           'api.full_illustration_runtime':'project_registration,render_tables',
           'api.agent_runtime.numeric_table_model':'build_numeric_table,iter_observations,cell_source,pack_cell'}
    if reg.get('addition_scenarios') or reg.get('cash_scenarios'):
        api['dividend_curve'] = 'estimate,select_source'
        api['api.full_illustration_contract'] += ',CashScenario,AdditionScenario,NumericRole'
    access = [f'api:{m}:{names}' for m,names in api.items()] + ['code:live:run_trial']
    plain = ['\n'.join(b['raw_text'] for b in pr.layout(ref)['blocks']) for ref in ('brochure','clause')]
    plain.extend(path_for(m).read_text(encoding='utf8') for m in api)
    table_queries = [q for q in source if q.startswith('t')]
    plain.extend(text for label,text in inputs(pr,table_queries) if not label.startswith('version-'))
    full = sum(map(count, plain))
    groups = [['start','kit'],source,access]
    def read_all(path, queries):
        pages = []
        for _ in range(100):
            with ledger(path) as db:
                result, more, sent = render(inputs(pr,queries),db)
            pages.append(count(result))
            if not more:
                return pages
        raise RuntimeError('分页没有收敛')
    with TemporaryDirectory(dir=pr.out) as temp:
        path = Path(temp)/'audit.db'
        first = [read_all(path, q) for q in groups]
        warm = [read_all(path, q) for q in groups]
        cold = [sum(read_all(Path(temp)/'other-job.db', q)) for q in groups]
    totals = [sum(v) for v in first]
    hot = sum(sum(v) for v in warm)
    if totals != cold:
        raise ValueError('不同任务的初读记录相互影响')
    return dict(evidence_checked=len(reg['evidence']), interface_modules=list(api),
                full_paragraphs_modules_and_target_rows=full,
                brief_and_kit=totals[0], targeted_source=totals[1], targeted_api=totals[2],
                first_read=sum(totals), first_pages=sum(map(len,first)), reread=hot, repeat_calls=len(warm),
                full_to_first_pct=round(100*(1-sum(totals)/full),2),
                repeat_reduction_pct=round(100*(1-hot/sum(totals)),2))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('pid', type=int)
    p.add_argument('--history', action='store_true', help='另计本款已完成 worker 的工具回传正文')
    args = p.parse_args()
    pr = Product(args.pid)
    count = counter()
    data = dict(product=pr.pid, encoding='o200k_base', mode='local_text_replay', model_calls_during_replay=0)
    data['skill_tokens'] = count((DEV/'skills/insurance-illustration/SKILL.md').read_text(encoding='utf8'))
    data['dispatch_tokens'] = count(brief(pr))
    old_spec = pr.out/'dispatch/spec.md'
    if old_spec.is_file():
        data['previous_dispatch_tokens'] = count(old_spec.read_text(encoding='utf8'))
    if args.history:
        data['prior'] = profile(pr,count)
    stats = data['replay'] = replay(pr,count)
    folder = pr.out / 'worker-input'
    folder.mkdir(exist_ok=True,parents=True)
    path = folder / ('cost-with-history.json' if args.history else 'cost.json')
    path.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    print(f"#{pr.pid} 复核{stats['evidence_checked']}处，离线正文整读{stats['full_paragraphs_modules_and_target_rows']} "
          f"选读{stats['first_read']} 重读{stats['reread']}，详见 {path.relative_to(DEV).as_posix()}")


if __name__ == '__main__':
    main()
