"""Read the signed notes and layout index of the selected edition."""
from functools import lru_cache
from pathlib import Path
from build import read
ROOT=Path(__file__).resolve().parent.parent
OUT=ROOT/'citations'


def check(value, *reason):
    if not value:
        raise ValueError(reason)


@lru_cache(maxsize=1)
def paths():
    return read(OUT/'note_layouts.json')


@lru_cache(maxsize=4)
def loaded(pid,name):
    item=paths()[str(pid)][name]
    path=ROOT/item['layout_key']
    return read(path)


def note_layouts(product_id,document_id,digest):
    item=paths().get(str(product_id),{}).get('brochure',{})
    if (item.get('document_id'),item.get('source_sha256'))!=(document_id,digest):
        return []
    return [loaded(product_id,'brochure')]


@lru_cache(maxsize=4)
def notes(pid):
    return read(OUT/f'{pid}.notes.json')


def scoped_notes(product_id,table,publication):
    source=table['source_ref']
    ref=publication['sources'][source]
    check(note_layouts(product_id,ref['document_id'],ref['source_sha256']),'note version',product_id)
    groups=notes(product_id)
    if len(groups)>1:
        pages={cell['original']['location']['page'] for row in table['rows'] for cell in row['cells'].values()
               if (cell.get('original') or {}).get('source_ref')==source and
               ((cell.get('original') or {}).get('location') or {}).get('page')}
        for attr,field in [('case_id','case_ids'),('table_key','table_keys')]:
            if len(groups)>1 and table.get(attr):
                matches=[g for g in groups if table[attr] in g[field]]
                if matches:
                    groups=matches
        if len(groups)>1 and pages:
            groups=[g for g in groups if pages.intersection(g['table_pages'])]
    check(len(groups)==1,'ambiguous note source',product_id,table.get('case_id'),table.get('table_key'))
    return [dict(text=n['text'],page=n['page'],source_ref=source) for n in groups[0]['notes']]
