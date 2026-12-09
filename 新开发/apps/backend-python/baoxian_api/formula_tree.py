"""Resolve explicitly declared formula dependencies within one current product."""

from collections import defaultdict
from graphlib import CycleError, TopologicalSorter


def build_formula_tree(product_id, rows):
    by_key = defaultdict(list)
    for row in rows:
        if row['product_id'] != product_id:
            raise ValueError('formula_product_mismatch')
        key = row['definition'].get('result_key')
        if isinstance(key, str) and key.strip():
            by_key[key].append(row['id'])

    nodes = []
    graph = {}
    used = set()
    for row in rows:
        definition = row['definition']
        node_id = row['id']
        dependencies = []
        targets = set()
        issues = []
        declared = definition.get('dependencies')
        if not isinstance(declared, list) or not isinstance(definition.get('result_key'), str) or not definition['result_key'].strip():
            issues.append('dependency_inventory_missing')
        if row['review_status'] != 'supported' or definition.get('unresolved'):
            issues.append('formula_requires_review')
        if any(page.get('status') != 'read' for page in row.get('evidence_pages', [])):
            issues.append('source_unavailable')
        for item in declared if isinstance(declared, list) else ():
            if not isinstance(item, dict):
                issues.append('invalid_dependency')
                continue
            edge = dict(item)
            kind = item.get('kind')
            if kind == 'formula':
                key = item.get('result_key')
                matches = by_key.get(key, []) if isinstance(key, str) else []
                edge['formula_id'] = matches[0] if len(matches) == 1 else None
                if len(matches) == 1:
                    targets.add(matches[0])
                else:
                    issues.append('ambiguous_formula' if matches else 'missing_formula')
            elif kind == 'missing':
                issues.append('missing_dependency')
            elif kind not in ('policy_input', 'engine') or not item.get('name'):
                issues.append('invalid_dependency')
            dependencies.append(edge)
        checked = row.get('numeric_artifact_readback', [])
        for reference in definition.get('numeric_artifacts', []):
            available = any(check.get('status') == 'read' and
                            all(check.get(k) == v for k, v in reference.items()) for check in checked)
            dependencies.append({**reference, 'kind': 'published_table',
                                 'product_id': product_id, 'available': available})
            if not available:
                issues.append('table_unavailable')
        graph[node_id] = targets
        used.update(targets)
        nodes.append({'formula_id': node_id, 'title': row['title'], 'definition': definition,
                      'document_id': row['document_id'], 'dependencies': dependencies,
                      'issues': issues})

    sorter = TopologicalSorter(graph)
    try:
        sorter.prepare()
    except CycleError:
        pass  # Independent acyclic branches can still be resolved.
    by_id = {node['formula_id']: node for node in nodes}
    resolved = set()
    visited = set()
    while sorter.is_active():
        ready = sorter.get_ready()
        for node_id in ready:
            node = by_id[node_id]
            if graph[node_id] - resolved:
                node['issues'].append('incomplete_dependency')
            if not node['issues']:
                resolved.add(node_id)
        visited.update(ready)
        sorter.done(*ready)
    for node_id in graph.keys() - visited:
        by_id[node_id]['issues'].append('cycle_in_dependency_chain')
    return {'product_id': product_id, 'roots': sorted(graph.keys() - used),
            'dependencies_resolved': bool(nodes) and len(resolved) == len(nodes), 'nodes': nodes}
