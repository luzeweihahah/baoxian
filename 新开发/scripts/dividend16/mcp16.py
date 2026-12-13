"""Probe every new product through the pinned stdio tools after service startup."""
import asyncio,sys,os,json
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from freeze import CUT,read,write
async def main():
    stage=len(sys.argv)==2
    pin=read(CUT/('checks-'+sys.argv[1])/'pin.json' if stage else CUT/'active.json')
    root=CUT/pin['release']
    path=root/'app/published_mcp.py'
    if stage:
        script=path.read_text(encoding='utf8')
        assert script.count('http://127.0.0.1:3001')==1
        path=CUT/('checks-'+pin['release'])/'staged_mcp.py'
        path.write_text(script.replace('http://127.0.0.1:3001','http://127.0.0.1:18718'),encoding='utf8')
    params=StdioServerParameters(command=sys.executable,args=['-B','-X','utf8',str(path)],
           env=dict(INSURANCE_MCP_CLIENT_TOKEN=os.environ['STAGE_TOKEN'] if stage else read(CUT/'private/keys.json')['reader'],PUBLISHED_EDITION=pin['sha256']))
    report={}
    async with stdio_client(params) as (r,w), ClientSession(r,w) as s:
        await s.initialize()
        async def call(name,**args):
            result=await s.call_tool(name,args)
            assert not result.isError,(name,args.get('product_id'))
            return json.loads(result.content[0].text)
        for pid,p in read(root/'manifest.json')['products'].items():
            if not p.get('source_id'):continue
            i=int(pid)
            item=await call('get_product',product_id=i)
            assert item['edition']==p['edition']
            query=item['options']['example']
            evidence=await call('read_insurance_evidence',product_id=i)
            assert evidence['formulas']
            q=dict(product_id=i,conditions=query)
            amount=await call('calculate_insurance_premium',**q)
            val=await call('query_insurance_years',**q,years=[1],metrics=['cash_value'])
            table=await call('full_illustration',**q,limit=1)
            assert table['edition']==pin['sha256'] and len(table['rows'])==1
            assert float(amount['basic_amount'])>0 and val['rows'][0]['cash_value']!=None
            report[pid]=dict(years=table['total_rows'],formulas=len(evidence['formulas']),status=table['guarantee_status'])
    assert len(report)==16
    write(CUT/('checks-'+pin['release'])/('stage-mcp16.json' if stage else 'mcp16.json'),report)
    print('MCP',len(report),'products OK')
asyncio.run(main())
