from common import *
from baoxian_api.independent_audit.picture_source import prepare
import pypdfium2 as pdfium
def main():
    ids=[]
    for i in products():
        p=prod(i)
        rec=read(p/'brochure.witness.json')
        issues=[q for q in rec['issues'] if q[0]=='image_requires_review']
        if issues:
            ids.append((i,issues))
            data=(p/'brochure.pdf').read_bytes()
            if not (p/'pixels/source.json').exists():
                try:
                    source=prepare(data,p/'pixels')
                    dump(p/'pixels/source.json',source)
                    print(i,'pixel check',len(source['regions']),source['issues'])
                except Exception as ex:print(i,'pixel error',str(ex)[:160])
    sys.path.insert(0,str(aud/'multi-native-blind-20261211/batch100'))
    from recover_picture_tables import read_picture,get_engine
    engine=get_engine()
    for i,regions in ids:
        folder=prod(i)
        with pdfium.PdfDocument(str(folder/'brochure.pdf')) as doc:
            for n,(_,pg,bbox) in enumerate(regions):
                try:
                    image=doc[pg-1].render(scale=1.75).to_pil()
                    image.save(folder/f'page-{pg}.png')
                    # PDFium image bounds are bottom-origin PDF points. Raster crop accepts top-origin points.
                    _,height=doc[pg-1].get_size()
                    area=[bbox[0],height-bbox[3],bbox[2],height-bbox[1]]
                    table=read_picture(doc,dict(page=pg,bbox=area),folder,'ocr-v2-'+str(n),engine)
                    dump(folder/f'ocr-v2-{n}.json',table)
                    print(i,pg,table.get('rows'),table.get('columns'),table.get('counts'))
                except Exception as e:print(i,pg,'ocr error',repr(e)[:180])
if __name__=='__main__':main()

