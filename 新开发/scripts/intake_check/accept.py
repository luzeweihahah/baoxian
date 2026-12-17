"""Run the local release-independent checks. Emit one small JSON receipt, never a matrix."""
import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import socket
import subprocess
import sys
import time
import traceback

DEV = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
SKILL = DEV/'skills/insurance-illustration/scripts'
sys.path.insert(0,str(SKILL))
from measure_usage import measure
from receipt import check_archive, report


def read(path):
    return json.loads(path.read_text('utf-8-sig'))


def save(path,value):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    tmp.replace(path)


def session_file(sid):
    root=Path(os.environ.get('CODEX_HOME',Path.home()/'.codex'))/'sessions'
    file, = root.rglob(f'rollout-*-{sid}.jsonl')
    return file


def bind_worker(root, thread):
    """Recover a native task's attribution without sending the transcript into the conversation."""
    with session_file(thread).open('rb') as stream:
        meta=json.loads(next(stream))['payload']
        row=next(json.loads(line)['payload'] for line in stream if b'"type":"token_usage_record"' in line[:128])
    if not meta.get('agent_path') or meta.get('id')!=thread or row['thread_id']!=thread:
        raise ValueError('需要独立 worker 的 thread id')
    parent=meta['source']['subagent']['thread_spawn']['parent_thread_id']
    save(root/'dispatch/meter.json',dict(worker=thread,coordinator=parent,agent=meta['agent_path'],
                                         turn=row['root_turn_id']))


def start_preview(root, port, out, py):
    """Leave this local, read-only preview running. Never replace an occupied service."""
    with socket.socket() as probe:
        probe.bind(('127.0.0.1',port))
    with (out/'preview.out').open('ab') as stdout, (out/'preview.err').open('ab') as stderr:
        process=subprocess.Popen(py+[DEV/'apps/illustration-review/intake_preview.py',root,'--port',str(port)],
            cwd=DEV,stdin=subprocess.DEVNULL,stdout=stdout,stderr=stderr,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),start_new_session=os.name!='nt')
    (out/'preview.pid').write_text(str(process.pid),encoding='ascii')
    for _ in range(180):
        if process.poll() is not None:
            break
        with socket.socket() as probe:
            probe.settimeout(.2)
            if probe.connect_ex(('127.0.0.1',port))==0:
                return
        time.sleep(.25)
    raise ValueError(f'预览未就绪，见 {out.name}/preview.err')


def meter(root, output):
    spec = read(root/'dispatch/meter.json')
    worker = measure(session_file(spec['worker']),spec['worker'],spec.get('dispatch'),
                     agent=spec.get('agent'),root_turn=spec['turn'] if spec.get('agent') else None)
    if spec.get('model') and (set(worker['model_calls'])!={spec['model']} or worker['effort']!=spec['effort']):
        raise ValueError('worker 实际模型或推理档位与测试要求不符')
    save(output/'worker-usage.json',worker)
    coordinator = measure(session_file(spec['coordinator']),spec['coordinator'],turn=spec['turn'])
    save(output/'coordinator-at-acceptance.json',coordinator)
    compact = {}
    for name,item,key in [('worker',worker,'worker-usage'),('coordinator',coordinator,'coordinator-at-acceptance')]:
        row={k:item[k] for k in ('total_tokens','uncached_input_tokens','output_tokens',
                                  'uncached_input_plus_output','input_cache_pct','completed')}
        row['calls']=sum(item['model_calls'].values())
        baseline=DEV/'.runtime/intake-266/independent'/f'{key}.json'
        if baseline.exists() and output!=baseline.parent:
            prior=read(baseline)
            for k in ('total_tokens','uncached_input_plus_output','uncached_input_tokens'):
                row[k+'_change_pct']=round((item[k]/prior[k]-1)*100,2)
        compact[name]=row
    if not worker['completed']:
        raise ValueError('worker 尚未结束，最终用量暂不可用')
    save(output/'usage-summary.json',compact)
    return compact


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pid',type=int)
    parser.add_argument('--build',action='store_true',help='Rebuild the worker snapshot first')
    parser.add_argument('--port',type=int,help='Also verify the local preview form')
    parser.add_argument('--start-preview',action='store_true',help='Start a new local preview on an unused --port')
    parser.add_argument('--worker',help='Bind a native Codex worker thread and its owning request')
    parser.add_argument('--receipt-only',action='store_true',help='Read a previously checked matching snapshot')
    parser.add_argument('--meter',action='store_true')
    parser.add_argument('--json',action='store_true',help='Return machine-readable summary instead of one line')
    args=parser.parse_args()
    pid=args.pid
    if args.receipt_only and args.build:
        parser.error('receipt-only does not rebuild')
    if args.start_preview and (not args.port or not 1024<=args.port<=65535):
        parser.error('Specify the new loopback port via --port')
    if args.worker:
        args.meter=True
    root=DEV/f'.runtime/intake-{pid}'
    out=root/'independent'
    out.mkdir(parents=True,exist_ok=True)
    auto=out/'run.json'
    stages=[]
    py=[sys.executable,'-X','utf8','-B']
    from hashlib import sha256
    def digest(p):
        return sha256(p.read_bytes()).hexdigest()
    def stage(label,cmd):
        log=out/f'{label}.log'
        start=time.monotonic()
        with log.open('w',encoding='utf8') as f:
            rc=subprocess.run(cmd,cwd=DEV,stdout=f,stderr=subprocess.STDOUT,
                env={**os.environ,'PYTHONUTF8':'1'},timeout=1500).returncode
        stages.append(dict(stage=label,seconds=round(time.monotonic()-start,2),code=rc,log=log.name))
        save(out/'progress.json',stages)
        if rc:
            raise RuntimeError(f"{label} failed. {log.name} "+log.read_text('utf8',errors='replace')[-340:])
        return log

    result=dict(product=pid,started=datetime.now(timezone.utc).isoformat(),passed=False,stages=stages)
    try:
        if args.build:
            stage('build',py+[DEV/f'scripts/intake_{pid}/build{pid}.py'])
        if not args.receipt_only:
            for key in ('reference','prepare','verify'):
                stage(key,py+[HERE/f'{key}{pid}.py'])
        evidence=read(out/'acceptance.json')
        snapshot=digest(root/f'published/{pid}.json.gz')
        if not (snapshot==evidence['candidate']==read(root/'preview/intake.json')['snapshot_sha256']
                and evidence['product']==pid and evidence['archive']==digest(root/f'preview/data/{pid}.json')):
            raise ValueError('产物或存档已变化，不能沿用早先结果')
        if evidence['differences'] or evidence['gaps']:
            raise ValueError('有待解释的差异或非预期缺项，请查看 acceptance.json')
        result['source']=check_archive(root,evidence)
        summary=read(stage('inspect',py+[SKILL/'inspect_demo.py','--archive','intake','--intake-root',root,
                                         '--trial',str(pid),'--summary']))
        t=summary['trial']
        if not t['business_entry_executed'] or not t['rows'] or t['gaps'] or t['guarantee']!='complete':
            raise ValueError('业务复验不完整，请检查 inspect.log')
        result.update(snapshot=snapshot,catalog=summary['directory_count'],main=t['rows'],display=t['display'],
                      original=evidence['original'],trials=evidence['disjoint_trials'],invalid=evidence['invalid_rejected'])
        if args.start_preview:
            start_preview(root,args.port,out,py)
        if args.port:
            stage('form', ['node',HERE/f'form{pid}.mjs',str(args.port)])
            result['preview']=f'http://127.0.0.1:{args.port}/?product={pid}'
        if args.worker:
            (root/'dispatch').mkdir(exist_ok=True)
            bind_worker(root,args.worker)
        if args.meter:
            result['usage']=meter(root,out)
        report(root,result)
        result['passed']=True
    except Exception as exc:
        result['error']=str(exc)[:540]
        (out/'error.log').write_text(traceback.format_exc(),encoding='utf8')
    result['finished']=datetime.now(timezone.utc).isoformat()
    save(auto,result)
    compact={k:v for k,v in result.items() if k not in ('snapshot','started','finished','stages','source','usage')}
    if 'usage' in result:
        compact['uncached_plus_output']={k:v['uncached_input_plus_output'] for k,v in result['usage'].items()}
    if args.json or not result['passed']:
        print(json.dumps(compact,ensure_ascii=False,separators=(',',':')))
    else:
        cells=sum(group['cells'] for group in result['trials'])
        missing=sum(group.get('expected_gaps',0) for group in result['trials'])
        print(f"PASS #{pid} 原格{result['original']} 试算{cells}格 预期缺项{missing} "
              f"反例{result['invalid']} {result.get('preview','')} {out.relative_to(DEV)}/验收报告.md")
    raise SystemExit(0 if result['passed'] else 1)


if __name__=='__main__':
    main()
