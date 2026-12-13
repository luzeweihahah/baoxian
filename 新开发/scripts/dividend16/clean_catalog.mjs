// Check the real 47-product catalog through both archive and trial renders.
import {openForm} from '../intake_check/form.mjs';
import {writeFileSync} from 'node:fs';
import assert from 'node:assert/strict';
const port=Number(process.argv[2]),base='http://127.0.0.1:'+port;
const version=process.argv[3];
const catalog=await (await fetch(base+'/data/catalog.json')).json();
const report={};
assert.equal(catalog.length,47);
for(const {id,name} of catalog){
  const {w,q,field,text,all,until}=await openForm(id,port);
  const clean=()=>{
    assert.equal(text('h1'),name);
    assert.equal(q('.policy-evidence,.curve-help,.curve-summary,.case-context,[name="dividend_scenario_id"]'),null);
    assert.doesNotMatch(text('#workspace'),/说明书参考案例|100% 代表说明书参考情景|本次红利试算假设|实际利率以保司公布为准|已预填参考投保条件/);
    assert.ok(all('#originals a').length>=4);
  };
  try{
    clean();
    const cases=all('#scenario option').length;
    assert.ok(cases>0 && q('#table-target tbody tr'));
    for(let i=1;i<cases;i++){
      q('#scenario').value=String(i);
      q('#scenario').dispatchEvent(new w.Event('change',{bubbles:true}));
      clean();
      assert.ok(q('#table-target tbody tr'));
    }
    if(cases>1){
      q('#scenario').value='0';
      q('#scenario').dispatchEvent(new w.Event('change',{bubbles:true}));
    }
    q('[data-mode="live"]').click();
    await until(()=>q('#trial-form')||q('#workspace [role="alert"]'));
    clean();
    assert.ok(field('amount'));
    assert.equal(field('table_key'),null);
    if(name.includes('分红型'))assert.ok(field('dividend_option')&&field('dividend_factor'));
    report[id]={cases,hasDividendMethod:!!field('dividend_option'),sources:all('#originals a').length};
    if(Object.keys(report).length%10===0)console.log('forms',Object.keys(report).length);
  }finally{w.close();}
}
writeFileSync(new URL('../../.runtime/codex-cutover-20261212/checks-'+version+'/clean-forms-'+port+'.json',import.meta.url),JSON.stringify(report,null,2));
console.log('catalog',Object.keys(report).length,'passed');
