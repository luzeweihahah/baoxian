"""Replay retained extraction evidence and recompute cash checks from native v2.

No acquisition, normalization, PDF parsing, model call or service write occurs.
"""
import argparse
import ast
from decimal import Decimal
import hashlib
import json
import operator
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'apps' / 'backend-python'))
from baoxian_api.agent_runtime.numeric_table_model import iter_observations
from baoxian_api.formula_tree import build_formula_tree
from baoxian_api.numeric_artifact_workflow import read_received_numeric


def require(condition, message):
    if not condition:
        raise ValueError(message)


def expression(text, inputs):
    """Evaluate only the finite arithmetic syntax used by the retained pilot."""
    binary = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
              ast.Div: operator.truediv}
    compare = {ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt,
               ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge}

    def visit(node):
        if isinstance(node, ast.Constant) and type(node.value) in (bool, int, float):
            return node.value if type(node.value) is bool else Decimal(str(node.value))
        if isinstance(node, ast.Name):
            value = inputs[node.id]
            return value if type(value) is bool else Decimal(str(value))
        if isinstance(node, ast.BinOp) and type(node.op) in binary:
            return binary[type(node.op)](visit(node.left), visit(node.right))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return not visit(node.operand)
        if isinstance(node, ast.BoolOp) and type(node.op) in (ast.And, ast.Or):
            return (all if isinstance(node.op, ast.And) else any)(visit(v) for v in node.values)
        if isinstance(node, ast.Compare) and all(type(op) in compare for op in node.ops):
            values = [visit(node.left)] + [visit(v) for v in node.comparators]
            return all(compare[type(op)](a, b) for op, a, b in zip(node.ops, values, values[1:]))
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == 'max' and not node.keywords and node.args):
            return max(visit(v) for v in node.args)
        raise ValueError('unsupported_replay_expression')

    return visit(ast.parse(text, mode='eval').body)


def replay(evidence_dir, numeric_dir):
    hashes, cache = {}, {}

    def load(directory, name, expected=None):
        path = directory / name
        if path not in cache:
            body = path.read_bytes()
            hashes[str(path)] = hashlib.sha256(body).hexdigest()
            cache[path] = body
        if expected:
            require(hashes[str(path)] == expected, f'digest_mismatch:{name}')
        return json.loads(cache[path])

    selected = load(evidence_dir, 'selected.json')
    docs = {d['type']: d for d in selected['documents']}
    cash_doc = docs['cash_value_table']
    layout_hash = '6b0163ec872960d27aad55bcca4274269ebe57736e00b4021e40701165084ece'
    payload_hash = '417126999e5635b52c5c405c3b95ea42b1e144c490ed01cb3c7f0745ff97ccdb'
    layout = load(numeric_dir, 'cash_value_table.layout.json', layout_hash)
    require(cash_doc['layout.json_sha256'] == layout_hash, 'selected_layout_mismatch')
    source = dict(product_id=selected['product_id'], document_id=cash_doc['document_id'],
                  source_sha256=cash_doc['sha256'], layout_version=layout['schema'],
                  layout_sha256=layout_hash, layout_revision_id=layout_hash,
                  document_version_id='3fc55e2783ec05190f4304f8241fb1cd2752fdaae9bc6ca618bc74d5a277fade',
                  payload_sha256=payload_hash)
    # The receiver alone hashes the numeric bytes; other objects use load's cache.
    numeric_path = numeric_dir / 'numeric-v2.json'
    record = read_received_numeric(source, numeric_path.read_bytes())
    hashes[str(numeric_path)] = payload_hash
    clause = load(evidence_dir, 'clause.layout.json', docs['clause']['layout.json_sha256'])
    package = load(evidence_dir, 'final-package.json')
    storage = load(evidence_dir, 'persistence-receipt.json')
    require(storage['status'] == 'passed' and storage['idempotent'], 'saved_persistence_failed')
    require(storage['object']['sha256'] == hashes[str(evidence_dir / 'final-package.json')],
            'saved_package_digest_mismatch')
    audit_receipt = load(evidence_dir, 'audit-receipt.json')
    provenance = load(evidence_dir, 'provenance.json')
    acquisition = load(evidence_dir, 'batch01-product-112.json')
    require(acquisition['index']['id'] == selected['product_id'] == 112, 'product_mismatch')
    tables = {t['table_id']: t for t in layout['tables']}
    blocks = {b['block_id']: b for b in clause['blocks']}
    for formula in package['formulas']:
        for evidence in formula['evidence']:
            ref = evidence['reference']
            require(evidence['source_sha256'] == package['reading_scope'][str(evidence['document_id'])]['source_sha256'],
                    'formula_source_mismatch')
            if 'block_id' in ref:
                block = blocks[ref['block_id']]
                require(block['page_number'] == evidence['page'] and block['raw_text'] == evidence['quote'],
                        'clause_evidence_mismatch')
            elif 'table_id' in ref:
                table = tables[ref['table_id']]
                require(table['page'] == evidence['page'] and ref['rows'] == [0, len(table['grid']) - 1]
                        and ref['columns'] == [0, len(table['grid'][0]) - 1], 'table_evidence_mismatch')
            else:
                require(any(c['context_id'] == ref.get('context_id') and c['text'] == evidence['quote']
                            for c in layout['contexts']), 'context_evidence_mismatch')

    cases = load(evidence_dir, 'term-test-cases.json')
    by_key = {f['definition']['result_key']: f['definition'] for f in package['formulas']}
    for case in cases:
        branch = next(b for b in by_key[case['result']]['branches'] if expression(b['when'], case['inputs']))
        value = expression(branch['expression'], case['inputs'])
        require(branch['id'] == case['branch'], 'term_branch_mismatch')
        require(abs(value - Decimal(str(case.get('expected', case['actual'])))) < Decimal('0.00000001'),
                'term_value_mismatch')
    require(len(cases) == audit_receipt['case_count'] == 105, 'term_case_count_mismatch')

    model = load(evidence_dir, 'cash-model.json')
    freeze = load(evidence_dir, 'freeze.json')
    require(freeze['layout_bytes_sha256'] == layout_hash and freeze['source_sha256'] == source['source_sha256'],
            'freeze_identity_mismatch')
    saved_audit = load(evidence_dir, 'cell-audit.json')
    key = lambda row: (row['segment'], row['policy_year'], row['age'])
    audits = {key(row): row for row in saved_audit}
    require(len(audits) == len(saved_audit), 'duplicate_audit')
    exceptions = {key(row): row for row in model['exceptions']}
    models = {(m['segment'], m['policy_year']): m for m in model['models']}
    holdout = {tuple(k) for k in freeze['holdout_keys']}
    seen, coordinates = set(), set()
    pure_max, after_max, fallback_count, held_count = Decimal(0), Decimal(0), 0, 0
    tolerance = Decimal(str(freeze['absolute_tolerance']))
    samples = []
    for row in iter_observations(record['result']):
        cond, origin = row['conditions'], row['source']
        k = (row['segment'], cond['policy_year'], cond['age'])
        require(k not in seen, 'duplicate_v2_cell')
        seen.add(k)
        table = tables[origin['table_id']]
        r, c = origin['row'], origin['column']
        raw = table['grid'][r][c][0]
        require(origin['page'] == table['page'] and row['raw'] == raw and Decimal(row['value']) == Decimal(raw),
                'v2_source_value_mismatch')
        require(int(table['grid'][r][0][0]) == cond['policy_year'] and int(table['grid'][0][c][0]) == cond['age'],
                'v2_axis_mismatch')
        coordinates.add((origin['table_id'], r, c))
        saved = audits[k]
        require(all(saved[name] == cond[name] for name in ('sex', 'payment_years', 'term_years'))
                and all(saved[name] == origin[name] for name in ('page', 'table_id', 'row', 'column'))
                and Decimal(str(saved['value'])) == Decimal(row['value']), 'audit_source_mismatch')
        age = Decimal(cond['age'])
        knots = [(Decimal(str(a)), Decimal(str(v))) for a, v in models[k[:2]]['knots']]
        a, b = max(pair for pair in knots if pair[0] <= age)
        c_age, d = min(pair for pair in knots if pair[0] >= age)
        prediction = b if a == c_age else ((c_age - age) * b + (age - a) * d) / (c_age - a)
        error = abs(prediction - Decimal(row['value']))
        fallback = error > tolerance
        require(fallback == saved['fallback'] == (k in exceptions), 'fallback_mismatch')
        after = Decimal(str(exceptions[k]['value'])) if fallback else prediction
        require(abs(prediction - Decimal(str(saved['prediction']))) < Decimal('0.00000001')
                and abs(after - Decimal(str(saved['after_fallback']))) < Decimal('0.00000001'), 'fit_audit_mismatch')
        require(saved['holdout'] == (k in holdout), 'holdout_mismatch')
        held_count += k in holdout
        fallback_count += fallback
        pure_max = max(pure_max, error)
        after_max = max(after_max, abs(after - Decimal(row['value'])))
        if len(samples) < 3:
            samples.append(dict(source=origin, conditions=cond, value=row['value'], measure=row['measure']))
    expected_coordinates = {(t['table_id'], r, c) for t in layout['tables'] for r in range(1, len(t['grid']))
                            for c in range(1, len(t['grid'][r])) if t['grid'][r][c][0] not in ('', None)}
    require(coordinates == expected_coordinates and seen == audits.keys() and len(seen) == 5675,
            'missing_or_extra_cells')
    require(after_max <= tolerance, 'fallback_over_tolerance')
    formulas = [dict(id=n, product_id=112, **row) for n, row in enumerate(package['formulas'], 1)]
    return dict(schema='native-v2-ingestion-demo-v1', product_id=112,
                roles={'acquisition': 'retained BATCH-01 receipt', 'extractor': 'retained external Codex package',
                       'reviewer': 'retained independent audit receipt', 'replayer': 'local Decimal recomputation'},
                replayed={'provenance': provenance, 'audit': audit_receipt, 'persistence': storage,
                          'publication_gate': package['publication_gate']},
                recomputed=dict(term_cases=len(cases), cells=len(seen), held_out=held_count,
                                fallback_cells=fallback_count, pure_max_error=str(pure_max),
                                fallback_max_error=str(after_max), full_source_coordinates_checked=True,
                                full_saved_audit_checked=True, sample=samples),
                formula_tree=build_formula_tree(112, formulas), evidence_sha256=hashes,
                limits=['Frozen parsed layout equivalence, not independent PDF truth.',
                        'Frozen model replay; no fresh model training or external agent execution.',
                        'Fallback uses observed cells; it is not independent generalization accuracy.',
                        'Single-premium basis interpretation and contractual/legal review remain pending.'],
                pdf_reads=0, normalization_calls=0, production_writes=0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--evidence-dir', type=Path, required=True)
    parser.add_argument('--numeric-dir', type=Path, required=True)
    output = parser.add_mutually_exclusive_group(required=True)
    output.add_argument('--output-dir', type=Path)
    output.add_argument('--stdout', action='store_true', help='Emit one receipt without filesystem writes')
    args = parser.parse_args()
    result = replay(args.evidence_dir, args.numeric_dir)
    body = json.dumps(result, ensure_ascii=False, indent=2)
    if args.stdout:
        print(body)
    else:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        (args.output_dir / 'demo-receipt.json').write_text(body, encoding='utf-8')
        (args.output_dir / 'formula-tree.json').write_text(
            json.dumps(result['formula_tree'], ensure_ascii=False, indent=2), encoding='utf-8')
        print(args.output_dir / 'demo-receipt.json')


if __name__ == '__main__':
    main()
