import assert from 'node:assert/strict';
import {writeFileSync} from 'node:fs';
import {setTimeout as wait} from 'node:timers/promises';
import {openForm} from './form.mjs';

const {base,w,calls,q,text,all,field,change,until}=await openForm(267,8767);
const rows=()=>all('#table-target tbody tr');
const value=(year,col)=>rows()[year-1].querySelector('[data-column="'+col+'"]').textContent.trim().replaceAll(',','');
const payments=()=>[...field('payment_period').options].map(o=>o.value).filter(Boolean).sort();
assert.match(text('#workspace'),/中邮臻享一生（心意A款）/);
assert.equal(rows().length,65);
assert.equal(all('#table-target thead tr').length,2);
assert.match(text('#table-target thead'),/红利利益/);
assert.match(text('#table-target thead'),/保证利益/);
assert.equal(value(1,7),'744');
assert.equal(value(65,17),'2852494');
assert.match(text('.case-context').replace(/\s/g,''),/注7/);
const links=all('#originals a').map(a=>a.pathname);
assert.equal(links.length,4);
for(const href of links){
  const r=await fetch(base+href,{method:'HEAD'});
  assert.ok(r.ok && r.headers.get('content-type').includes('pdf'));
}
q('[data-mode="live"]').click();
await until(()=>field('payment_period'));
assert.equal(field('payment_period').value,'5');
assert.deepEqual(payments(),['10','3','5']);
assert.match(text('#trial-form'),/现金红利/);
assert.equal(field('dividend_option').value,'paid_up');
assert.equal(field('curveMode').value,'estimate');
assert.ok(!field('coverage_years'));
const submit=async()=>{
  const n=calls.length;
  assert.ok(q('#trial-form').checkValidity());
  q('#trial-form').requestSubmit();
  await until(()=>calls.length>n && rows().length>0 && !q('#trial-form button.primary').disabled);
};
change(field('payment_period'),3);
change(field('amount'),200000);
await wait(550);
await submit();
assert.equal(calls[0].input.payment_years,3);
assert.equal(Number(calls[0].input.annual_premium),200000);
assert.equal(rows().length,65);
assert.equal(value(1,7),'1488');
assert.equal(value(5,7),'6547');
const baseDeath=value(15,5);
change(field('dividend_factor'),0);
await submit();
assert.equal(value(15,5),baseDeath);
assert.equal(value(15,17),baseDeath);
assert.equal(value(15,7),'0');
assert.equal(calls[1].input.dividend_factor,0);
change(field('age'),63);
assert.equal(field('payment_period').value,'3');
assert.ok(!field('payment_period').options || payments().length===1);
const evidence={entry:base,product:267,archiveYears:65,levels:2,links,calls,
  age63OnlyThreeYears:true,zeroFactorGuaranteeUnchanged:true};
writeFileSync(new URL('../../.runtime/intake-267/independent/form.json',import.meta.url),
  JSON.stringify(evidence,null,2));
console.log(JSON.stringify(evidence));
w.close();
