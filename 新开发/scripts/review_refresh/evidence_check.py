"""Exercise candidate hooks and, if present, the brochure worker's maps."""
from copy import deepcopy


def projection_check(pid,s,report,root):
    from baoxian_api.full_illustration_runtime import project_registration
    from baoxian_api.full_illustration_contract import validate_registration
    # This check is intentionally separate from the patch, and uses a copy.
    if not (root/f'.runtime/review-refresh-31/brochure/{pid}.map.json.gz').exists():
        return '未提供表格映射'
    import brochure
    candidate=deepcopy(s)
    # brochure.apply accepts the previous or current brochure SHA.
    brochure.apply(pid,candidate)
    r=candidate['full_illustration_registration']['registration']
    validate_registration(r)
    if any(v['layout_version']!='document-content-v1' for v in r['sources'].values()):
        return '登记结构通过。独立数值布局不在文字重投影范围'
    bodies={v['layout_key']:(root/v['layout_key']).read_bytes() for v in r['sources'].values()}
    projection=project_registration(r,bodies)
    assert len(projection['published_tables'])==len(r['tables'])
    return '合并布局登记重投影通过'


def hooks(ev):
    import build,product17,product20
    ev.install()
    results=[]
    for pid_str,info in ev.paths().items():
        pid=int(pid_str)
        source=info['brochure']
        doc=source['document_id']
        layouts=build.note_layouts(pid,doc,source['source_sha256'])
        assert len(layouts)==1 and layouts[0]['document_id']==doc
        assert not build.note_layouts(pid,doc,'0'*64)
        report=ev.read(ev.OUT/f'{pid}.json')
        publication=dict(sources=info,evidence={},tables=[])
        for group in report['notes']:
            for case in group['case_ids']:
                table=dict(table_key=group['table_keys'][0],case_id=case,source_ref='brochure',rows=[])
                notes=build.footnote_text(pid,table,publication)
                assert notes and [n['text'] for n in notes]==[n['text'] for n in group['notes']]
        if pid==17:
            product17.compact_archive_sources(publication)
            assert all(k in publication['evidence'] for k in report['preview_groups'])
        if pid==20:
            refs=product20.excerpts(source['layout_sha256'])
            assert len(refs)==7
        results.append(dict(pid=pid,note_sections=len(report['notes']),
                            note_pages=sum(len(g['notes']) for g in report['notes']),
                            registration=report['tests']['projection']))
    return results
