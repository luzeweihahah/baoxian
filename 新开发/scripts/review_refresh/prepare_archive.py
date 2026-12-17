"""Write only the isolated review-current cache, reusing exact input matches."""
from collections import Counter
from final_replay import FINAL, CANDIDATE
from replay_run import PREVIEW, REL, read, save, digest, sha


def counts(case):
    tables = case['tables']
    if not tables or not tables[0]['rows']:
        raise ValueError('No first table')
    gaps = [sum(bool(c.get('gap')) for row in t['rows'] for c in row['cells']) for t in tables]
    return dict(tables=len(tables), main=gaps[0], all=sum(gaps), years=len(tables[0]['rows']))


def main():
    archive = PREVIEW/'review-current'
    dest = CANDIDATE/'review-current'
    manifest = read(CANDIDATE/'comparison.json')
    catalog = read(archive/'catalog.json')
    seal = read(REL/'seal.json')
    checked, stats, totals = set(), [], Counter()
    if sorted(x['id'] for x in catalog) != sorted(map(int,manifest['products'])):
        raise ValueError('Product mismatch')
    for product in catalog:
        pid = product['id']
        original_file = archive/f'{pid}.json'
        item = read(original_file)
        replay = read(FINAL/f'candidate/{pid}.json.gz')
        revision = manifest['products'][str(pid)]
        assert sha(CANDIDATE/f'published/{pid}.json.gz') == revision['candidate_sha256'] == replay['stamp']['sources'][str(pid)]
        traces=[]
        for idx,prior in enumerate(item['scenarios']):
            q=prior['trialInputs']
            key=digest(q)
            response=replay['results'][key]
            now=response['case']
            assert now['release_id']==revision['base_receipt']['release_id']
            for doc in response.get('documents',[]):
                if all(t['id']!=doc['id'] for t in item['documents']):
                    item['documents'].append(doc)
            now.update(archive=prior.get('archive'),trialInputs=q)
            before,after=counts(prior),counts(now)
            traces.append(dict(index=idx,input_sha256=key,trace=response['trace'],before=before,after=after))
            item['scenarios'][idx] = now
            totals.update(after)
            totals['scenarios']+=1
            totals['no_main_gap']+=int(not after['main'])
        for doc in item['documents']:
            name = f"originals/{doc['id']}.pdf"
            if name not in checked:
                assert sha(REL/name)==seal[name]
                checked.add(name)
            assert doc['sha']==seal[name]
        assert product['cases']==len(traces)
        missing=sum(t['after']['main'] for t in traces)
        note=(f'隔离候选，所选场景首表有 {missing} 格缺项，可查看原因。' if missing else
              '隔离候选，所选场景首表无缺项。')
        for target in (product,item):
            target.update(note=note,partial=bool(missing),refreshed=True)
        report=dict(id=pid,scenarios=traces,original_sha256=sha(original_file),
                    candidate_sha256=revision['candidate_sha256'])
        save(dest/f'{pid}.json',item)
        save(dest/f'{pid}.stats.json',report)
        stats.append(report)
    save(dest/'summary.json',stats)
    save(dest/'catalog.json',catalog)
    totals.update(products=len(catalog), originals=len(checked))
    save(CANDIDATE/'archive-review.json',dict(totals=totals,files={p.name:sha(p) for p in dest.glob('*.json')}))
    print(dict(totals))


if __name__=='__main__':
    main()
