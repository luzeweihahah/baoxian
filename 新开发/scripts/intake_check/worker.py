"""Short, incremental input for an isolated intake worker. Run from 新开发/."""
import argparse
from contextlib import contextmanager
import json
import os
import sqlite3
import subprocess
import sys
import time

from worker_kit import DEV, ENGINE, RELEASE, Product, sha
from worker_read import pieces

BUDGET = 5600
STARTER = '''"""Isolated build. Product-specific bindings and checks live alongside this file."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'intake_check'))
from worker_kit import BATCH, Product, block, cell, role, load_live, encode, sha, receipt

PID = {pid}
product = Product(PID)
live = load_live()


def build():
    sources, bodies, layouts = product.read_sources()
    # assemble(product) reads product.layouts / .sources / .docs / .identity.
    # Return the keyword arguments for Product.project. Supply this product's rules only.
    from assemble{pid} import assemble
    return product.project(**assemble(product))


if __name__ == '__main__':
    from verify{pid} import verify
    product.verify_and_save(live, build(), verify)
'''


def initial_script(pr):
    if pr.merged or (RELEASE / f'published/{pr.pid}.json.gz').exists():
        raise ValueError('正式版已有该产品，换版不生成首接脚本')
    path = DEV / f'scripts/intake_{pr.pid}/build{pr.pid}.py'
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open('x', encoding='utf8', newline='\n') as f:
            f.write(STARTER.format(pid=pr.pid))
    except FileExistsError:
        return f'{path.name} 已存在，未改动'
    return (f'已创建 {path.relative_to(DEV).as_posix()}。同目录补 assemble{pr.pid}.assemble(product) 返回 '
            f'Product.project 关键字参数、hooks{pr.pid}.install()、verify{pr.pid}.verify(package) 返回含非空 trials 的字典。')


def brief(pr):
    if pr.merged:
        raise ValueError('已接入产品走换版流程')
    pid = pr.pid
    return (f'独立接入 #{pid} {pr.product["name"]}。按最新 insurance-illustration Skill，在新开发/ 下运行 '
            f'.venv-python/Scripts/python.exe -B -X utf8 scripts/intake_check/worker.py {pid} start kit。'
            '按选择器分批读同版正文、表头和 API。按真实来源绑定正常利益、交费和所有适用红利方式；'
            '原表、变额、边界、估算分开自测，保留缺因。可用 --init 生成入口，--build 做隔离自测。'
            f'仅写 scripts/intake_{pid}/ 和 .runtime/intake-{pid}/ 的本款产物，保留 dispatch、independent、preview。'
            '不改共享代码或正式服务，不运行 HTTP/stdio。交付候选、verification.json 和短报告。仅回摘要和未决。')


def status(pr):
    report = pr.out / 'verification.json'
    pkg = pr.out / f'published/{pr.pid}.json.gz'
    if not report.is_file() or not pkg.is_file():
        raise ValueError('没有完整的自测包和 verification.json')
    result = json.loads(report.read_bytes())
    digest = sha(pkg.read_bytes())
    if (result['package']['sha256'] != digest or result.get('product') != pr.product['name']
            or not result['trials']):
        raise ValueError('自测文件与候选不一致')
    return f"#{pr.pid} 自测 {len(result['trials'])} 组，候选 {digest[:12]}"


def source_lines(items):
    """Make even a long paragraph or a very wide source row addressable without truncation."""
    for label, text in items:
        for start in range(0, max(1, len(text)), 240):
            part = text[start:start+240]
            suffix = f'+{start}' if len(text) > 240 else ''
            yield f'{label}{suffix} {part}\n'


@contextmanager
def ledger(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=15)
    try:
        db.execute('CREATE TABLE IF NOT EXISTS emitted (key TEXT PRIMARY KEY, digest TEXT NOT NULL)')
        db.execute('BEGIN IMMEDIATE')
        yield db
        db.commit()
    finally:
        db.close()


def render(items, db, budget=BUDGET, *, repeat=False):
    """Remember only lines sent to this worker. One ledger row per source location tracks its latest value."""
    seen = {} if repeat else dict(db.execute("SELECT key,digest FROM emitted"))
    local, sent, result = set(), {}, []
    n = skipped = 0
    more = False
    # The footer is part of the output cap. Only count a fragment when its full text fits.
    for line in source_lines(items):
        label = line.split(' ', 1)[0]
        key = sha(label.encode())
        digest = sha(line.encode())
        if (key, digest) in local:
            continue
        local.add((key, digest))
        if seen.get(key) == digest:
            skipped += 1
            continue
        size = len(line.encode())
        if more or n + size > budget-112:
            more = True
            # Reopening a previously completed, multi-page selection must expose later pages too.
            if repeat:
                db.execute("DELETE FROM emitted WHERE key=?", (key,))
                continue
            break
        sent[key] = digest
        n += size
        result.append(line)
    if more:
        result.append('还有内容，原命令续读（去掉 --repeat）。\n')
    elif not result:
        result.append('已读，无变化。需要重显时加 --repeat。\n' if skipped else '没有结果。\n')
    if more and not sent:
        raise ValueError('单条超过预算，请增加 --budget')
    if sent:
        db.executemany('INSERT OR REPLACE INTO emitted VALUES (?,?)', sent.items())
    return ''.join(result), more, len(sent)


def inputs(pr, selectors):
    # Include only relevant version IDs. A new source version with the same excerpts must be visible.
    keys = {q.split(':', 1)[0] for q in selectors}
    if any(k.startswith(('b:', 'b?', 'c:', 'c?', 'tb:', 'tc:', 'tr:', 'tv:')) for k in selectors):
        for key, ref in (('b','brochure'),('c','clause'),('r','rate_table'),('v','cash_value_table')):
            if any(q.startswith((key+':', key+'?', 't'+key+':')) for q in selectors):
                pr.layout(ref)
                s = pr.sources[ref]
                yield 'version-'+key, f'{s["document_id"]}@{s["layout_sha256"][:16]}'
    if 'api' in keys or 'code' in keys or 'kit' in keys:
        yield 'engine', f'{RELEASE.name} {ENGINE.parent.name[:14]}'
    yield from pieces(pr, selectors)


def short_build(pr, folder):
    """Keep verbose output on disk. Forward a compact summary or the last actionable traceback."""
    script = DEV / f'scripts/intake_{pr.pid}/build{pr.pid}.py'
    if not script.is_file():
        raise ValueError(f'{script.name} 尚未创建')
    folder.mkdir(exist_ok=True, parents=True)
    path = folder / f'build-{time.time_ns()}.log'
    with path.open('xb') as handle:
        proc = subprocess.run([sys.executable, '-X', 'utf8', '-B', script], cwd=DEV,
                              stdout=handle, stderr=subprocess.STDOUT)
    location = path.relative_to(DEV).as_posix()
    if proc.returncode:
        with path.open('rb') as f:
            f.seek(max(0, path.stat().st_size-4096))
            tail = f.read().decode('utf8', errors='replace').splitlines()[-5:]
        print('FAIL', location)
        for line in tail:
            print(line[:160])
        return proc.returncode
    print(status(pr), '日志', location)
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__, epilog=
        "例：267 start  或  267 b:142-147 tb:3:h,2 api:live:run_trial code:267.hooks:policy "
        "ref:dividends:1。api:api.full_illustration_contract 查看冻结引擎。")
    p.add_argument('pid', type=int)
    p.add_argument('selectors', nargs='*')
    p.add_argument('--job', help='同一 worker 内任务名。在普通终端运行时用不同名称分开任务。')
    p.add_argument('--repeat', action='store_true', help='忽略之前的已读记录，完整回看该选择')
    p.add_argument('--budget', type=int, default=BUDGET, help='单次读取的 UTF-8 字节上限')
    action = p.add_mutually_exclusive_group()
    action.add_argument('--init', action='store_true', help='只创建首接 build 入口，不改已有文件')
    action.add_argument('--build', action='store_true', help='运行本款的本地候选构建与自测')
    action.add_argument('--brief', action='store_true', help='生成独立 worker 的短任务说明')
    action.add_argument('--status', action='store_true', help='仅核实已有自测包的摘要，不重建')
    args = p.parse_args()
    if not 1200 <= args.budget <= 32768:
        p.error('预算为 1200 到 32768 字节')
    if (args.build or args.brief or args.status) and args.selectors:
        p.error('构建、派工、查已有包与读源分别调用')
    scope = os.getenv('CODEX_THREAD_ID') or os.getenv('ORCA_DISPATCH_ID')
    if not (scope or args.job or args.brief or args.status or args.init or args.build):
        p.error('当前终端没有线程 ID，请用 --job 指定独立任务名')
    job = sha(json.dumps([scope, args.job], ensure_ascii=False).encode())[:24]
    try:
        pr = Product(args.pid)
        folder = pr.out / 'worker-input' / job
        if args.brief:
            print(brief(pr))
            return 0
        if args.status:
            print('已有记录', status(pr), '未重跑')
            return 0
        if args.build:
            return short_build(pr, folder)
        if args.init:
            print(initial_script(pr))
            if not args.selectors:
                return 0
        with ledger(folder / 'seen.db') as db:
            body, _, _ = render(inputs(pr, args.selectors or ['start']), db, args.budget, repeat=args.repeat)
            sys.stdout.buffer.write(body.encode('utf8'))
            sys.stdout.buffer.flush()
    except (ValueError, KeyError, OSError, sqlite3.Error) as e:
        p.exit(1, f'读取失败 {str(e)[:235]}\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
