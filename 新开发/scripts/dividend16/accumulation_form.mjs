// Exercise the sealed HTML, change the live rate and read the actual rendered balance cells.
import {openForm} from '../intake_check/form.mjs';
import assert from 'node:assert/strict';
import {writeFileSync} from 'node:fs';
import {setTimeout as pause} from 'node:timers/promises';
const port=Number(process.argv[2]), edition=process.argv[3];
const base='http://127.0.0.1:'+port;
const get=globalThis.fetch;
const responses=[];
globalThis.fetch=async(url,init={})=>{
  assert.equal(new URL(url).origin,base);
  const headers=new Headers(init.headers);
  if(process.env.STAGE_TOKEN) headers.set('Authorization','Bearer '+process.env.STAGE_TOKEN);
  const res=await get(url,{...init,headers});
  if(init.method==='POST' && /\/api\/trial\/\d+$/.test(String(url))) responses.push(await res.clone().json());
  return res;
};
const requested=process.argv.slice(4).map(Number);
const ids=requested.length?requested:[511,510,528,360,164,513,363,265,411,412,16,23,214,215,220,364,415,512,514,519,520,521,526,542,552,554,251075493778654,17];
const log={};
for (const id of ids) {
  const {w,field,q,all,until,change,calls}=await openForm(id,port);
  try {
    q('[data-mode="live"]').click();
    await until(()=>field('dividend_option'));
    if(id===16){
      assert.equal(q('[name="dividend_option"] [value="accumulate"]'),null);
      assert.equal(field('accumulation_rate'),null);
      console.log(id,'storage is not an interest option');
      continue;
    }
    if(field('dividend_option').value!=='accumulate') change(field('dividend_option'),'accumulate');
    await pause(380);
    assert.ok(!field('curveMode'));
    assert.equal(field('dividend_factor').value,'100');
    const adjustable=[17,265,360,363,411,412,511,513].includes(id);
    const inferred=[164,214,215,220,415,528,542,251075493778654].includes(id);
    const baseline=[23,164,214,215,220,364,415].includes(id)?1.75:2;
    const mode=adjustable?'assumption':inferred?'implied':'disclosed';
    if(adjustable){
      const control=field('accumulation_rate');
      assert.deepEqual([...control.options].map(o=>o.value),['1.75','2','custom']);
      assert.equal(control.value,'1.75');
    }else{
      assert.equal(field('accumulation_rate'),null);
      assert.equal(field('custom_rate'),null);
      assert.equal(q('[data-rate-mode="'+mode+'"] strong').textContent,String(baseline)+'%');
    }
    const runs=log[id]=[];
    let guaranteed;
    async function run(rate){
      if(rate!=null) change(field('accumulation_rate'),rate);
      if(rate==='custom') change(field('custom_rate'),'0');
      const count=calls.length;
      const form=q('#trial-form');
      assert.ok(form.checkValidity(),id+' invalid form '+JSON.stringify([...new w.FormData(form)]));
      form.requestSubmit();
      for(let n=0;n<3200;n++){
        if(calls.length>count && q('#table-target tbody tr')) break;
        if(q('#trial-message') && !q('#trial-form button.primary')?.disabled && q('#trial-message').textContent)throw Error(q('#trial-message').textContent);
        await pause(50);
      }
      assert.equal(calls.length,count+1);
      const input=calls.at(-1).input;
      assert.equal(input.dividend_option,'accumulate');
      assert.equal(input.dividend_factor,100);
      if(rate!=null)assert.equal(input.accumulation_rate,rate==='custom'?0:Number(rate));
      const cas=responses.at(-1).case,t=cas.tables[0];
      assert.equal(cas.dividendMethod.rateMode,mode);
      const used=adjustable?(rate==='custom'?0:Number(rate??1.75)):baseline;
      assert.equal(Number(cas.dividendMethod.rate),used);
      assert.equal(Number(cas.curve.accumulationRate),used/100);
      if(!adjustable)assert.equal(input.accumulation_rate,undefined);
      const matches=t.columns.flatMap((c,j)=>c.category==='non_guaranteed' && /累[计积]红利/.test(c.headers.join('').replace(/\s+/g,''))?[j]:[]);
      assert.equal(matches.length,1,'balance column '+id);
      const col=matches[0];
      assert.ok(t.rows.every(r=>r.cells[col].amount!=null && !r.cells[col].gap),id+' gap');
      const amounts=all('#table-target tbody tr').map(r=>Number(r.querySelector('[data-column="'+col+'"]').textContent.replaceAll(',','')));
      assert.deepEqual(amounts,t.rows.map(r=>Number(r.cells[col].amount)));
      const guarantee=t.rows.map(r=>r.cells.filter((_,j)=>t.columns[j].category==='guaranteed').map(c=>c.amount));
      if(guaranteed)assert.deepEqual(guarantee,guaranteed);
      guaranteed=guarantee;
      runs.push({rate:used,mode,source:cas.dividendMethod.rateSource,
                 intervals:Object.keys(cas.curve?.impliedRates??{}).length,
                 column:col,header:t.columns[col].headers,years:amounts.length,first:amounts[0],last:amounts.at(-1)});
    }
    await run();
    if(adjustable && !process.env.PRESETS_ONLY){
      await run('2');
      assert.equal(runs[0].first,runs[1].first);
      assert.equal(runs[0].rate,1.75);
      assert.equal(runs[1].rate,2);
      assert.ok(runs[1].last>runs[0].last,JSON.stringify(runs));
      if(id===511 || id===360){
        await run('custom');
        assert.ok(runs[0].last>runs[2].last);
      }
    }
    console.log(id,runs.map(r=>[r.rate,r.last]));
    writeFileSync(new URL('../../.runtime/accumulation-20261213/form-'+edition+'-'+port+(process.env.PRESETS_ONLY?'-defaults':'')+'.json',import.meta.url),JSON.stringify(log,null,2));
  } finally { w.close(); responses.length=0; }
}
