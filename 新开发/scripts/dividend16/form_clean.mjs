// Exercise the public product form before and after submitting twice.
import {openForm} from '../intake_check/form.mjs';
import assert from 'node:assert/strict';
import {writeFileSync} from 'node:fs';
import {setTimeout as pause} from 'node:timers/promises';
const port=Number(process.argv[2] || 5173);
const base='http://127.0.0.1:'+port;
const request=globalThis.fetch, log=[];
globalThis.fetch=async(url,init={})=>{
  const target=new URL(url);
  assert.equal(target.origin,base);
  const headers=new Headers(init.headers);
  if(process.env.STAGE_TOKEN)headers.set('Authorization','Bearer '+process.env.STAGE_TOKEN);
  const response=await request(url,{...init,headers});
  if(init.method==='POST' && /^\/api\/trial\/\d+$/.test(target.pathname)){
    const result=await response.clone().json();
    log.push({status:response.status,keys:result.table_keys,posted:JSON.parse(init.body)});
  }
  return response;
};
for(const pid of (process.argv.slice(3).length?process.argv.slice(3).map(Number):[552])){
  const {w,q,all,field,change,calls,until,text}=await openForm(pid,port);
  try{
    q('[data-mode="live"]').click();
    await until(()=>field('payment_period'));
    await pause(400);
    const submit=async()=>{
      const prior=calls.length;
      assert.ok(q('#trial-form').checkValidity());
      q('#trial-form').requestSubmit();
      await until(()=>calls.length>prior&&q('#table-target tbody tr'));
    };
    const before=!!field('table_key');
    await submit();
    const after=!!field('table_key');
    const info={pid,before,after,choices:all('[name="table_key"] option').map(n=>n.value),
      example:!!field('dividend_scenario_id'),note:!!q('.policy-evidence,.curve-help,.curve-summary'),
      returned:log.at(-1).keys,reference:log.at(-1).posted.dividend_scenario_id};
    console.log(info);
    assert.equal(after,false,'unexpected cash table selector');
    assert.equal(info.example,false);
    assert.equal(info.note,false);
    assert.doesNotMatch(text('#workspace'),/说明书参考案例|100% 代表说明书参考情景|按我们每半年确定的红利累积利率/);
    assert.equal(all('#originals a').length,4);
    if(pid===552){
      assert.equal(field('dividend_option').value,'accumulate');
      assert.ok(info.reference);
      assert.equal(field('accumulation_rate'),null);
      assert.equal(q('[data-rate-mode="disclosed"] strong').textContent,'2%');
      change(field('amount'),Number(field('amount').value)*2);
      await submit();
      assert.equal(log.at(-1).posted.accumulation_rate,undefined);
      assert.equal(log.at(-1).posted.table_key,undefined);
      assert.equal(field('table_key'),null);
      assert.match(text('thead'),/累积红利/);
      change(field('coverage_years'),'6');
      await submit();
      assert.equal(log.at(-1).posted.coverage_years,6);
      assert.equal(all('#table-target tbody tr').length,6);
      change(field('dividend_option'),'cash');
      await submit();
      assert.equal(log.at(-1).posted.dividend_option,'cash');
      assert.ok(log.at(-1).posted.dividend_scenario_id);
      assert.equal(log.at(-1).posted.accumulation_rate,undefined);
      assert.equal(field('table_key'),null);
      assert.equal(field('dividend_scenario_id'),null);
      assert.equal(q('.policy-evidence,.curve-help,.curve-summary'),null);
      assert.ok(log.every(r=>r.status===200 && r.posted.table_key===undefined));
      writeFileSync(new URL('../../.runtime/clean-552-'+port+'.json',import.meta.url),
          JSON.stringify({info,calls,results:log.map(({status,keys})=>({status,keys}))},null,2));
      console.log('Both terms, both dividend methods and resubmission passed');
    }
  }finally{w.close();}
}
