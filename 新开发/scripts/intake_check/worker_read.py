"""Bounded, addressable pieces of the actual sources and frozen API, with no model calls."""
import ast
from functools import lru_cache
import json
import re
from pathlib import Path

from worker_kit import BATCH, DEV, RELEASE, ENGINE

REF = DEV / 'skills/insurance-illustration/references'
KINDS = dict(b='brochure', c='clause', r='rate_table', v='cash_value_table')


def numbers(expr, size):
    """Zero-based, inclusive index ranges. Don't silently clip a requested source index."""
    for s in expr.split(','):
        span = s.split('-')
        if len(span) > 2 or not all(x.isdigit() for x in span):
            raise ValueError(f'需要索引或闭区间，收到 {s}')
        a, b = int(span[0]), int(span[-1])
        if not 0 <= a <= b < size:
            raise ValueError(f'{s} 越界，可用 0..{size - 1}')
        yield from range(a, b+1)


def path_for(name):
    if name == 'kit':
        return Path(__file__).with_name('worker_kit.py')
    parts = name.split('.')
    if not all(re.fullmatch(r'[a-zA-Z0-9_]+', p) for p in parts):
        raise ValueError('仅限模块标识')
    if parts[0].isdigit() and len(parts) == 2:
        pid, part = parts
        path = DEV / f'scripts/intake_{pid}/{part}{pid}.py'
    elif parts[0] == 'api' and len(parts) >= 2:
        path = ENGINE.joinpath(*parts[1:]).with_suffix('.py')
    elif len(parts) == 1:
        path = RELEASE / 'app' / (name + '.py')
    else:
        raise ValueError(f'未知模块 {name}')
    if not path.is_file() or not path.resolve().is_relative_to(DEV):
        raise ValueError(f'找不到 {name}')
    return path


@lru_cache(maxsize=24)
def parse_file(name, version):
    source = path_for(name).read_text(encoding='utf-8-sig')
    nodes = {}
    def collect(body, prefix=''):
        for node in body:
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                nodes[prefix + node.name] = node
                if isinstance(node, ast.ClassDef):
                    collect(node.body, prefix + node.name + '.')
    collect(ast.parse(source).body)
    return source.splitlines(), nodes


def module_chunks(query, short):
    name, _, spec = query.partition(':')
    path = path_for(name)
    lines, nodes = parse_file(name, (path.stat().st_mtime_ns, path.stat().st_size))
    if not short and not spec:
        raise ValueError('源码需指定函数名或行号，目录用 api:' + name)
    if not short and spec[:1].isdigit():
        ids = list(numbers(spec, len(lines)+1))
        if 0 in ids:
            raise ValueError('源码行号从 1 起')
    else:
        ids = []
        for key in (spec.split(',') if spec else nodes):
            if key not in nodes:
                raise ValueError(f'{name} 无 {key}。用 api:{name} 查看符号')
            node = nodes[key]
            line = node.lineno
            if short:
                if isinstance(node, ast.ClassDef):
                    fields = [n.target.id for n in node.body if isinstance(n, ast.AnnAssign)
                              and isinstance(n.target, ast.Name)]
                    sig = ' ' + ','.join(fields)
                else:
                    sig = '(' + ast.unparse(node.args) + ')'
                yield f'api:{name}:{key}', f'{key}{sig} L{line}-{node.end_lineno}'
            else:
                first = min([line] + [d.lineno for d in node.decorator_list])
                ids.extend(range(first, node.end_lineno+1))
    for i in dict.fromkeys(ids):
        yield f'{name}:{i}', lines[i-1]


def index_ranges(blocks):
    by_page = {}
    for i, block in enumerate(blocks):
        by_page.setdefault(block.get('page_number'), []).append(i)
    return ' '.join(f'p{p}={ns[0]}-{ns[-1]}' for p, ns in by_page.items())


def source_key(pr, ref):
    d = pr.docs[ref]
    return f'{d["id"]}@{pr.sources[ref]["layout_sha256"][:12]}'


def numeric_hints(pr, k, ref):
    doc = pr.docs[ref]
    path = BATCH / doc['structure']
    # A structure path can itself be a stream of revised cells. Never decode that stream as JSON.
    if path.suffix != '.json':
        alt = [BATCH / x for x in doc['review_evidence'] if '.structure' in x and x.endswith('.json')]
        if len(alt) != 1:
            yield k+'#', '逐格修订流，取表头核对分母'
            return
        path, = alt
    st = json.loads(path.read_bytes())
    if (st.get('product_id',pr.pid) != pr.pid or st.get('document_id',doc['id']) != doc['id']
            or st.get('source_sha256',doc['sha256']) != doc['sha256']):
        raise ValueError(f'{ref} 结构文件身份不同')
    if 'source_sha256' not in st:
        yield k+'#', f'{path.name} 未标原件摘要，按布局核对表头和分母'
        return
    hints = []
    for part in st.get('measure_intervals') or st.get('measure_segments') or st.get('sections') or []:
        if 'source_basis' in part:
            hints.append(f'p{part["pages"]} {part["source_basis"]}')
        elif 'measure' in part:
            hints.append(f'{part.get("start")}..{part.get("end")} {part["measure"]} {part.get("basis")}')
        elif 'input_basis' in part:
            basis = part['input_basis']
            if isinstance(basis, dict):
                basis = basis.get('printed_lines') or basis.get('searched')
            hints.append(f'p{part.get("start_page")}-{part.get("end_page")} {part.get("output_measure")} {basis}')
    if not hints:
        for page in st.get('pages', []):
            for seg in page.get('segments', []) if isinstance(page,dict) else []:
                if seg.get('basis'):
                    hints.append(str(seg['basis']))
    if not hints:
        yield k+'#', '未提取分母，取表头核实'
    for i, label in enumerate(dict.fromkeys(hints)):
        yield f'{k}#{i}', label


def card(pr):
    yield 'product', f'#{pr.pid} {pr.product["name"]} ' + ('换版·合并说明书' if pr.merged else '隔离首接')
    for k, ref in KINDS.items():
        d = pr.docs[ref]
        if k in 'bc':
            layout = pr.layout(ref)
            yield k, f'{ref} {source_key(pr, ref)} 块 {index_ranges(layout["blocks"])}'
            for i, table in enumerate(layout.get('tables', [])):
                rows = table['grid']
                head = ''.join(str(c[0]).strip() for c in (rows[0] if rows else []) if isinstance(c, list))
                yield f't{k}:{i}', (f'p{table["page"]} {len(rows)}×{table["column_count"]} '
                                     f'表头{table["header_rows"]} ' + ''.join(head.split())[:22])
        else:
            yield k, (f'{ref} {d["id"]}@{d["sha256"][:12]} 可读{d["readable"]} 缺{d["missing"]} '
                      f'修订{len(d["revisions"])}')
            yield from numeric_hints(pr, k, ref)
    yield 'read', ('b:块号或区间 c:块号 b?词1,词2 tb:表号:h,行号 tr/tv:表号:h '
                   'api:模块 code:模块:函数或行号 ref:文档:小节号 kit。表/行/块从0起，源码行从1起。')


def text_chunks(pr, k, arg, search):
    ref = KINDS[k]
    blocks = pr.layout(ref)['blocks']
    if search:
        terms = [s for s in arg.split(',') if s]
        indexes = [i for i, b in enumerate(blocks)
                   if any(t in ''.join(b['raw_text'].split()) for t in terms)]
        if not indexes:
            yield k+'?', f'无匹配 {arg}'
    else:
        indexes = numbers(arg, len(blocks))
    for i in indexes:
        b = blocks[i]
        yield f'{k}:{i}@p{b["page_number"]}', b['raw_text']


def table_chunks(pr, key, expr):
    ref = KINDS[key[1]]
    tables = pr.layout(ref)['tables']
    ident, _, rows = expr.partition(':')
    for j in numbers(ident, len(tables)):
        t = tables[j]
        ids = []
        for part in (rows or 'h').split(','):
            if part == 'h':
                ids.extend(t['header_rows'])
                if not t['header_rows']:
                    yield f'{key}:{j}:h', '无表头声明，指定实际行号'
            else:
                ids.extend(numbers(part, len(t['grid'])))
        for i in dict.fromkeys(ids):
            values = []
            for c in t['grid'][i]:
                if not isinstance(c, list):
                    values.append(str(c))
                    continue
                span = '' if c[1:] == [1, 1] else f'[{c[1]}x{c[2]}]'
                values.append(str(c[0]).replace('\n', r'\n') + span)
            yield f'{key}:{j}:{i}@p{t["page"]}', '|'.join(values)


def section_chunks(arg):
    name, _, index = arg.partition(':')
    if not re.fullmatch('[a-z0-9-]+', name):
        raise ValueError('文档名须为技能参考文件名（不带扩展名）')
    text = (REF / (name+'.md')).read_text(encoding='utf8')
    parts = re.split(r'(?m)^## ', text)[1:]
    if not index:
        for i, part in enumerate(parts):
            yield f'heading:{name}:{i}', part.splitlines()[0]
    else:
        for i in numbers(index, len(parts)):
            yield f'ref:{name}:{i}', parts[i].rstrip()


def pieces(pr, selectors):
    for item in selectors:
        key, _, arg = item.partition(':')
        if item == 'start':
            yield from card(pr)
        elif item == 'kit':
            yield from module_chunks('kit', True)
            yield 'build', ('--init 仅创建缺失的 build入口。product.read_sources() → sources,bodies,layouts，'
                            '键 brochure/clause/rate_table/cash_value_table。project 接收产品规则、证据、'
                            '表、费率数组、现价数组和界面选项。verify_and_save 先装 hooks 再调用 verify(package)。')
        elif key in ('b','c'):
            yield from text_chunks(pr, key, arg, False)
        elif item.startswith(('b?', 'c?')):
            yield from text_chunks(pr, item[0], item[2:], True)
        elif key in ('tb','tc','tr','tv'):
            yield from table_chunks(pr, key, arg)
        elif key in ('api','code'):
            yield from module_chunks(arg, key == 'api')
        elif key == 'ref':
            yield from section_chunks(arg)
        else:
            raise ValueError(f'未知选择器 {item}，查看 --help')
