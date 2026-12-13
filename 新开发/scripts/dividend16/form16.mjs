import {openForm} from '../intake_check/form.mjs';
import assert from 'node:assert/strict';
import {writeFileSync} from 'node:fs';
import {setTimeout as pause} from 'node:timers/promises';
const base='http://127.0.0.1:'+Number(process.argv[2]);
const edition=process.argv[3];
const request=globalThis.fetch;
globalThis.fetch=(url,init={})=>{
  assert.equal(new URL(url).origin,base);
  const headers=new Headers(init.headers);
  if(process.env.STAGE_TOKEN) headers.set('Authorization','Bearer '+process.env.STAGE_TOKEN);
  return request(url,{...init,headers});
};
const catalog=await (await fetch(base+'/data/catalog.json')).json();
assert.equal(catalog.length,47);
const result={};
for(const item of catalog.filter(r=>r.source_id)){
  const pid=item.id;
  const {w,q,all,text,field,change,until,calls}=await openForm(pid,+process.argv[2]);
  try{
    const rows=()=>all('#table-target tbody tr');
    assert.equal(text('h1'),item.name);
    assert.equal(all('#originals a').length,4);
    const archive=await (await fetch(base+'/data/'+pid+'.json')).json();
    assert.ok(archive.scenarios[0].tables[0].footnote_text.some(n=>n.kind==='source_note'));
    assert.equal(q('.source-note,.policy-evidence,.curve-help,.curve-summary'),null);
    const n=rows().length;
    assert.ok(n>0);
    assert.equal(all('#table-target .gap').length,0);
    const colCount=rows()[0].querySelectorAll('button').length;
    q('#table-target [data-column="3"]').click();
    assert.ok(q('#detail-body a').href.includes('pdf'));
    q('#detail').open=false;
    q('[data-mode="live"]').click();
    await until(()=>field('payment_period'));
    await pause(420);
    assert.ok(field('dividend_option').value);
    const premium=Number(field('amount').value);
    change(field('amount'),premium*2);
    const f=q('#trial-form');
    assert.ok(f.checkValidity(),text('#trial-form').slice(0,190));
    f.requestSubmit();
    await Promise.race([until(()=>calls.length && rows().length),pause(8900).then(()=>{if (!calls.length)throw Error('no trial '+pid+' '+text('#trial-message'))})]);
    assert.equal(rows().length,n);
    assert.equal(field('dividend_scenario_id'),null);
    assert.equal(field('table_key'),null);
    assert.ok(calls[0].input.dividend_scenario_id);
    assert.equal(q('.source-note,.policy-evidence,.curve-help,.curve-summary'),null);
    assert.equal(rows()[0].querySelectorAll('button').length,colCount);
    assert.equal(all('#table-target .gap').length,0);
    assert.equal(Number(calls[0].input.single_premium??calls[0].input.annual_premium),2*premium);
    result[pid]={years:n,columns:colCount,trial:calls[0],originals:4};
    console.log(pid,n,colCount);
  } finally{w.close()}
}
assert.equal(Object.keys(result).length,16);
writeFileSync(new URL('../../.runtime/dividend16/independent/form-'+edition+'-'+process.argv[2]+'.json',import.meta.url),JSON.stringify(result,null,2));
process.exit(0);

