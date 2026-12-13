import { useEffect, useState } from 'react';
import { authHeaders, readError } from './api';

type Scope = { category:string; status:string; observed_count:number; source:string; evidence?:{reason?:string;task_id?:number} };
type Data = {
  profile?: {status?:string;facts?:unknown[];message?:string};
  coverage:{scopes:Scope[]};
  quarters?:{period:string; reports: {current?:boolean;candidate?:{version?:string}}[];securities_filings:unknown[];securities_status?:string}[];
  dividend_statistics?:{status?:string;groups?:{basis?:string;scope?:string;years:{report_year:number;sample_count:number;quantile_percent?:{p50?:string|null}}[]}[];cumulative_disclosures?:unknown[]};
  citations:{category:string;original_url?:string;current?:boolean;version?:string;report_period?:string;fetched_at?:string}[];
  dossier_coverage?:{securities_manifest?:string;solvency_source_failures?:unknown[]};
  upstream_reviews?:{id:number;status:string}[];
};
const categories:Record<string,string>={legal_entity:'法人档案',solvency:'偿付能力',dividend:'历史红利',dividend_statistics:'红利披露',
  securities_quarterly_report:'证券报告',institution:'机构',institution_event:'机构沿革',shareholding:'股东信息'};
export default function CompanyDossier({token,id,name,onClose}:{token:string;id:number;name:string;onClose:()=>void}){
  const [data,setData]=useState<Data>();
  const [error,setError]=useState('');
  const base='/api/insurance/companies/'+id+'/materials';
  useEffect(()=>{
    const controller=new AbortController();
    setData(undefined);setError('');
    const params=new URLSearchParams({view:'dossier'});
    for(const key of ['legal_entity','shareholding','solvency','securities_quarterly_report','dividend']) params.append('categories',key);
    void (async()=>{
      try{
        const r=await fetch(base+'?'+params,{headers:authHeaders(token),signal:controller.signal});
        if(!r.ok)throw Error(await readError(r));
        const doc=await r.json() as Data;
        if(!controller.signal.aborted)setData(doc);
      }catch(e){if(!controller.signal.aborted)setError(e instanceof Error?e.message:'读取失败');}
    })();
    return ()=>controller.abort();
  },[token,base]);
  async function original(path:string){
    if(!path.startsWith(base+'/'))return;
    try{
      const r=await fetch(path,{headers:authHeaders(token)});
      if(!r.ok) throw Error(await readError(r));
      const url=URL.createObjectURL(await r.blob());
      const link=document.createElement('a');link.download='公司披露-'+id+'-'+path.split('/').pop();
      link.href=url;link.click();setTimeout(()=>URL.revokeObjectURL(url),60000);
    }catch(e){setError(e instanceof Error?e.message:'读取原件失败');}
  }
  const gaps=data?.coverage.scopes.filter(s=>['failed','partial','unavailable'].includes(s.status))??[];
  const docs=data?.citations.filter(c=>c.original_url?.startsWith(base+'/'))??[];
  const dividends=data?.dividend_statistics;
  return <section className="detail" aria-label="保司资料与披露">
    <button type="button" className="secondary" onClick={onClose}>收起资料</button>
    <h3>{name} · 档案与披露</h3>
    {error&&<p role="alert" className="error">{error}</p>}
    {!data&&!error&&<p role="status">正在读取已有披露…</p>}
    {data&&<>
      <p>法人档案 · {data.profile?.status==='unavailable'?'暂不可读':data.profile?.facts?.length?data.profile.facts.length+' 条已登记事实':'暂无已采集事实'}</p>
      <h4>偿付能力与财务报告</h4>
      {data.dossier_coverage?.securities_manifest==='failed'&&<p>证券报告目录读取失败</p>}
      {!!data.dossier_coverage?.solvency_source_failures?.length&&<p>部分偿付来源读取失败</p>}
      {!data.quarters?.length&&<p>尚无留存季度记录，覆盖范围未知。</p>}
      {data.quarters?.map(row=><p key={row.period}>{row.period} · 偿付报告 {row.reports.length} 份 · 财务报告 {row.securities_filings.length} 份</p>)}
      <h4>实际红利披露</h4>
      <p className="muted">按原始披露口径分组，不使用说明书的演示假设。</p>
      {dividends?.status==='unavailable'?<p>历史红利暂不可读。</p>:!dividends?.groups?.length&&<p>暂无可统计的年度样本，覆盖范围未知。</p>}
      {!!dividends?.cumulative_disclosures?.length&&<p>另有 {dividends.cumulative_disclosures.length} 条累积披露。</p>}
      {dividends?.groups?.map((g,k)=><details key={k}><summary>{g.scope} · {g.basis} · 第 {k+1} 组</summary>
        {g.years.map(y=><p key={y.report_year}>{y.report_year} 年 · 有效样本 {y.sample_count} · 实现率中位数 {y.quantile_percent?.p50!=null?y.quantile_percent.p50+'%':'未披露'}</p>)}</details>)}
      {gaps.map((g,i)=><p key={i}>{categories[g.category]??g.category} · {g.status==='partial'?'部分缺失':'获取失败或暂不可用'} {g.evidence?.reason} {g.evidence?.task_id?'任务 #'+g.evidence.task_id:''}</p>)}
      <p>待处理审查 {data.upstream_reviews?.filter(r=>r.status==='pending').length??0} 项 · 可查原件 {docs.length} 份</p>
      {docs.map((c,i)=><button type="button" className="secondary" key={i} onClick={()=>void original(c.original_url!)}>
        {categories[c.category]??c.category} {c.report_period} {c.version} {c.current===false?'历史版':c.current===true?'当前版':''} 下载原件</button>)}
    </>}
  </section>;
}
