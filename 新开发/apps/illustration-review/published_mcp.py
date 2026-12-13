"""Read-only stdio interface to one pinned edition of the local service."""
import json
import os
from typing import Any
import httpx
from mcp.server.fastmcp import FastMCP

mcp = FastMCP('baoxian')
base = os.getenv('INSURANCE_MCP_BASE_URL','http://127.0.0.1:3001').rstrip('/')
if httpx.URL(base).host != '127.0.0.1' or httpx.URL(base).scheme != 'http':
    raise ValueError('只允许本机服务')
edition = os.environ['PUBLISHED_EDITION']
client = httpx.Client(base_url=base,trust_env=False,timeout=240,
                      headers={'Authorization':'Bearer '+os.environ.pop('INSURANCE_MCP_CLIENT_TOKEN')})


def call(path, data=None):
    response = client.get(path) if data is None else client.post(path,json=data)
    if response.headers.get('x-product-edition') != edition:
        raise ValueError('本机发布版次已变更，请同步只读配置。')
    if not response.is_success:
        if response.status_code==404:
            raise ValueError('该产品或能力未在当前版开放，请重新查找。')
        if response.status_code==422:
            raise ValueError(response.json().get('message','需补充有效投保条件。'))
    response.raise_for_status()
    return response.json()


@mcp.tool()
def search_products(query:str=''):
    """按产品编号、名称或保司查找本版产品。空串列出全部。"""
    rows = call('/api/products?'+str(httpx.QueryParams({'q':query})))
    return rows or {'status':'not_found','items':[],'message':'当前正式目录无匹配产品，请核对编号或名称。'}


@mcp.tool()
def get_product(product_id:int):
    """返回产品、同版原件、发布登记及可选交费、期限和红利场景。"""
    data=call(f'/api/products/{product_id}')
    for doc in data['documents']:
        doc['url']=base+f"/originals/{doc['id']}.pdf"
    data['options']=call(f'/api/trial/{product_id}/options')
    data['formula_directory']=call(f'/api/products/{product_id}/evidence?limit=5')
    return data


@mcp.tool()
def read_insurance_evidence(product_id:int,formula_id:int|None=None,offset:int=0,limit:int=4,page:int|None=None):
    """先查同版责任或表列目录。指定 formula_id 读取引用，可指定原件页 page。按 next_offset 续读。"""
    params={'offset':offset,'limit':limit}
    if formula_id is not None:params['formula_id']=formula_id
    if page is not None:params['page']=page
    result=call(f'/api/products/{product_id}/evidence?'+str(httpx.QueryParams(params)))
    if formula_id is not None:
        result.pop('formulas',None)
        # Stay below the gateway inline budget. Do not drop the continuation cursor.
        refs=result['references']
        while len(refs)>1 and len(json.dumps(result,ensure_ascii=False))>4900:
            refs.pop()
            result['next_offset']=offset+len(refs)
    return result


@mcp.tool()
def get_insurance_benefit_requirements(product_id:int,group_key:str|None=None):
    """查已登记给付组。指定 group_key 时仅列该组条件、所需事实及对应公式。not_bound 表示没有可执行登记。"""
    data=call(f'/api/products/{product_id}/illustration/benefits/schema')
    groups=data.pop('groups',[])
    if group_key is None:
        return {k:data[k] for k in ('product_id','status','available_group_keys') if k in data}
    return dict(product_id=product_id,groups=[g for g in groups if g['group_key']==group_key],
                status=data['status'] if group_key in data.get('available_group_keys',[]) else 'not_bound')


@mcp.tool()
def calculate_insurance_benefits(product_id:int,group_keys:list[str],facts:dict[str,Any],
                                 valuations:dict[str,Any]|None=None,mode:str='strict'):
    """只使用已登记给付，先查所需条件。默认 strict，金额用十进制字符串，缺项保留，不补猜。"""
    return call(f'/api/products/{product_id}/illustration/benefits',
                dict(group_keys=group_keys,facts=facts,valuations=valuations or {},mode=mode))


@mcp.tool()
def calculate_insurance_premium(product_id:int, conditions:dict[str,Any]):
    """按 age、sex (male/female)、payment_years、scenario_axes 和一种金额 annual_premium、single_premium 或 basic_amount 报价。"""
    return call(f'/api/products/{product_id}/illustration/premium',conditions)


@mcp.tool()
def query_insurance_years(product_id:int, conditions:dict[str,Any], years:list[int],metrics:list[str]|None=None):
    """按报价条件和年度查现价 cash_value、保费 premium 等。保留缺项。"""
    return call(f'/api/products/{product_id}/illustration/years',dict(conditions,years=years,metrics=metrics))


@mcp.tool()
def full_illustration(product_id:int, conditions:dict[str,Any], table_index:int=0, offset:int=0, limit:int=10):
    """按报价条件生成完整演示并分页取表。按 options.paymentChoices 选交费期间，红利实现方式 dividend_option 取 dividendPolicy.methods 的 id。仅 rateMode=assumption 的累积生息产品接受自选 accumulation_rate（百分数）。其他产品按同版披露或推算的固定基准。可选 dividend_scenario_id、dividend_factor 百分比、partner_basic_amount。区分估算和保证。"""
    if min(table_index,offset)<0 or not 1<=limit<=30:
        raise ValueError('invalid table range')
    result=call(f'/api/products/{product_id}/illustration/page',
                dict(conditions=conditions,table_index=table_index,offset=offset,limit=limit))
    return dict(result,edition=edition,url=base+f'/?product={product_id}&mode=live')


if __name__ == '__main__':
    mcp.run(transport='stdio')
