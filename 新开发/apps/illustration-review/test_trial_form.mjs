import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {JSDOM} from 'jsdom';

const read = name => readFileSync(new URL(name,import.meta.url),'utf8');
const source = read('app.js');
const html = read('index.html');
const AsyncFunction = Object.getPrototypeOf(async function(){}).constructor;
const start = new AsyncFunction('document','history','location','FormData','fetch','setTimeout','clearTimeout',source);
const tick = () => new Promise(resolve => setImmediate(resolve));

const rules = JSON.parse(read('payment_rules.json'));
const conditions = {sex:'male',age:40,payment_years:5,annual_premium:'12000',coverage_years:15};
const table = {title:'样例',columns:[{label:'保证利益/保险费',headers:['保证利益','保险费（元）']},
  {label:'保证利益/现价',headers:['保证利益','现价（元）']}],missing:0,
  rows:[{year:1,cells:[{amount:'12000'},{amount:'1300',status:'estimated'}]}]};
const scenario = {conditions,tables:[table],guarantee_status:'complete'};
const policy = {distribution:'现金红利',methods:[
  {id:'cash',label:'现金领取'},{id:'paid_up',label:'购买交清增额保险'},
  {id:'accumulate',label:'累积生息',rateMode:'assumption'},{id:'offset',label:'抵交保费'}],
  default:'cash',documentId:19,page:7,quote:'假设 <保留> & 说明书原文。'};
const references = [{id:'one',method:'cash',pay:3},{id:'two',method:'addition',pay:5}];

async function page({id=112,mode='live',options={},scenarios=[scenario],response={}}={}) {
  const dom = new JSDOM(html,{url:'https://local.invalid/?product='+id+'&mode='+mode});
  const {window:w} = dom;
  w.HTMLElement.prototype.scrollIntoView = () => {};
  const product = {id,name:'试算',company:'测试',refreshed:true,note:'失效旧注记',cases:scenarios.length,
    scenarios,documents:[{id:19,available:true,type:'prospectus'}]};
  const choices = {axes:{},paymentChoices:rules[id],dividendPolicy:null,dividends:[],...options};
  const posts = [],terms = [],timers = new Map();
  const fetch = async (url,init) => {
    let data;
    if (url === '/data/catalog.json') data=[product];
    else if (url === '/data/'+id+'.json') data=product;
    else if (url.endsWith('/options')) data=choices;
    else if (url.endsWith('/term')) {
      terms.push(JSON.parse(init.body));
      data={kind:'fixed',native_input:true,years:10};
    } else if (url === '/api/trial/'+id) {
      posts.push(JSON.parse(init.body));
      data={case:scenario,status:'complete',term:{kind:'fixed',years:10,native_input:true},...response};
    } else assert.fail(url);
    return {ok:true,json:async () => data};
  };
  const query = selector => w.document.querySelector(selector);
  const input = name => query('[name="'+name+'"]');
  const change = (name,value) => {
    const el = input(name);
    assert.ok(el,name+' field missing');
    el.value=String(value);
    assert.equal(el.value,String(value));
    for (const type of ['input','change']) el.dispatchEvent(new w.Event(type,{bubbles:true}));
  };
  await start(w.document,w.history,w.location,w.FormData,fetch,
    func => {timers.set(func,func);return func;},key => timers.delete(key));
  return {query,input,change,posts,terms,w,
    flush:async () => {
      for (const f of timers.values()) {timers.delete(f);await f();}
    },
    submit:async () => {
      const count = posts.length;
      const form = query('#trial-form');
      assert.ok(form.checkValidity(),form.innerHTML);
      form.requestSubmit();
      await tick();
      assert.equal(posts.length,count+1);
      return posts.at(-1);
    }};
}
test('指定编号未命中或重复时，保留原链接且不加载默认产品',async()=>{
  for(const key of ['266','267','509','999999','','16&product=16','1e2']){
    const {window:w}=new JSDOM(html,{url:'https://local.invalid/?product='+key});
    const prior=w.location.href;
    const reads=[];
    await start(w.document,w.history,w.location,w.FormData,async url=>{
      reads.push(url);
      return {ok:true,json:async()=>[{id:16,name:'甲',company:'乙'}]};
    },setTimeout,clearTimeout);
    assert.deepEqual(reads,['/data/catalog.json']);
    assert.equal(w.location.href,prior);
    assert.match(w.document.querySelector('#workspace').textContent,/未找到指定产品/);
    assert.equal(w.document.querySelector('#trial-form'),null);
    w.close();
  }
});

test('编号精确匹配，名称可多选，来源 UUID 原样定位',async()=>{
  const {window:w}=new JSDOM(html,{url:'https://local.invalid/?product=404'});
  const uid='e45a119e-54de-4799-9afb-cfa1f315f107';
  await start(w.document,w.history,w.location,w.FormData,async()=>({ok:true,json:async()=>
    [16,162,316].map(id=>({id,name:'同名',company:'乙',source_id:id===316?uid:null}))
  }),setTimeout,clearTimeout);
  const search=w.document.querySelector('#search');
  for(const [q,n] of [['16',1],['#16',1],[uid,1],['同名',3],['#9',0]]){
    search.value=q;
    search.dispatchEvent(new w.Event('input'));
    assert.equal(w.document.querySelectorAll('[data-product]').length,n);
  }
  w.close();
});

test('112 交费期间合并不同保障年数的费率，不提交陈旧年期和金额字段',async () => {
  const {query,input,change,submit,flush,terms} = await page();
  assert.deepEqual([...input('payment_period').options].map(option => option.textContent),['一次性交清','3年交','5年交']);
  assert.equal(input('payment_period').value,'5');
  assert.equal(input('payment_years'),null);
  assert.equal(input('payment_mode'),null);
  change('payment_period',0);
  assert.equal(input('amountField').value,'single_premium');
  assert.equal(input('coverage_years').value,'');
  await flush();
  assert.deepEqual(terms.at(-1),{age:40,sex:'male',payment_mode:'single',scenario_axes:{}});
  assert.equal(input('coverage_years').value,'10');
  const post = await submit();
  assert.deepEqual(post,{sex:'male',age:40,payment_mode:'single',single_premium:'12000',scenario_axes:{},coverage_years:10});
  change('payment_period',3);
  assert.equal(input('amountField').value,'annual_premium');
  change('amountField','basic_amount');
  change('payment_period',5);
  const annual = await submit();
  assert.equal(annual.payment_mode,'annual');
  assert.equal(annual.payment_years,5);
  assert.equal(annual.basic_amount,'12000');
  assert.equal(annual.single_premium,undefined);
  assert.equal(annual.payment_period,undefined);
  assert.equal(query('th[scope=colgroup]').colSpan,2);
  assert.match(query('.legend').textContent,/金额单位/);
  assert.equal(query('td:last-child').textContent,'1,300');
});

test('年龄、性别及额外轴限制年期，无可选费率时明确提示',async () => {
  const {input,change,query} = await page();
  change('age',60);
  assert.equal(input('payment_period').type,'hidden');
  assert.match(query('#payment-field').textContent,/已确定.*一次性交清/);
  change('age',72);
  assert.match(query('#payment-field').textContent,/没有可选费率/);
  assert.ok(query('button.primary').disabled);
  change('age',52);
  change('sex','female');
  assert.deepEqual([...input('payment_period').options].map(o => o.value).filter(Boolean),['0','3']);
  assert.equal(input('payment_period').value,'');
  const missing = await page({options:{paymentChoices:[]}});
  assert.match(missing.query('#payment-field').textContent,/本产品暂无可选费率/);
  const other = await page({options:{axes:{plan:{required:true,allowed_values:[1,2]}},paymentChoices:[
    {axes:{plan:1},ages:{3:[40]}},{axes:{plan:2},ages:{0:[40]}}]}});
  other.change('axis:plan',2);
  assert.equal(other.input('payment_period').value,'0');
  other.change('axis:plan',1);
  assert.equal(other.input('payment_period').value,'3');
});

test('264 自动匹配交清参考案，页面不展示参考案和说明书摘录',async () => {
  const {input,query,submit,change} = await page({id:264,options:{curve:true,
    dividendPolicy:{...policy,methods:[policy.methods[1]],default:'paid_up'},
    dividends:[{id:'single',method:'addition',pay:0},references[1]]}});
  assert.equal(input('dividend_option').type,'hidden');
  assert.equal(input('dividend_option').value,'paid_up');
  assert.equal(input('dividend_scenario_id'),null);
  assert.equal((await submit()).dividend_scenario_id,'two');
  assert.match(query('#dividend-fields').textContent,/现金红利/);
  assert.match(query('#dividend-fields').textContent,/购买交清/);
  assert.doesNotMatch(query('#dividend-fields').textContent,/直接增额/);
  assert.equal(query('.policy-evidence,.curve-help'),null);
  assert.doesNotMatch(query('#workspace').textContent,/说明书参考案例|假设 <保留>/);
  change('payment_period',0);
  const post = await submit();
  assert.equal(post.dividend_scenario_id,'single');
  assert.equal(post.dividend_option,'paid_up');
  assert.equal(post.dividend_factor,100);
});

test('没有同方式案例可使用现金，未披露利率时使用首个预设，切换后彻底清除',async () => {
  const {input,change,submit} = await page({options:{dividendPolicy:policy,dividends:references}});
  change('dividend_option','accumulate');
  assert.equal(input('dividend_scenario_id'),null);
  assert.equal((await submit()).dividend_scenario_id,'one');
  assert.equal((await submit()).accumulation_rate,1.75);
  change('accumulation_rate','1.75');
  const post = await submit();
  assert.equal(post.accumulation_rate,1.75);
  assert.equal(post.dividend_option,'accumulate');
  change('dividend_option','paid_up');
  assert.equal(input('accumulation_rate'),null);
  assert.equal(input('dividend_scenario_id'),null);
  assert.equal((await submit()).dividend_scenario_id,'two');
  change('dividend_option','offset');
  const next = await submit();
  assert.equal(next.accumulation_rate,1.75);
  assert.equal(next.dividend_scenario_id,'one');
  assert.equal(next.dividend_option,'offset');
  change('payment_period',0);
  assert.equal(input('dividend_option').value,'cash');
  assert.equal(input('dividend_option').querySelector('[value=offset]'),null);
});

test('更新存档可直接填表，使用所选案例的实现方式和交费期间',async () => {
  const {input,query,w,submit} = await page({mode:'archive',options:{dividendPolicy:policy,dividends:references},
    scenarios:[scenario,{...scenario,conditions:{...conditions,payment_years:3},dividend_option:'accumulate'}]});
  assert.match(query('.chips').textContent,/存档已更新/);
  assert.doesNotMatch(query('#workspace').textContent,/失效旧注记/);
  query('#scenario').value='1';
  query('#scenario').dispatchEvent(new w.Event('change',{bubbles:true}));
  query('[data-reset-draft]').click();
  await tick();
  assert.equal(input('payment_period').value,'3');
  assert.equal(input('dividend_option').value,'accumulate');
  assert.equal(input('dividend_scenario_id'),null);
  assert.equal((await submit()).dividend_scenario_id,'one');
});

test('415 交至18岁与同年数的固定年交保持不同投保轴',async () => {
  const {input,change,submit} = await page({id:415,scenarios:[{...scenario,conditions:{...conditions,age:8,
    payment_years:10,scenario_axes:{payment_term_kind:'fixed_years'}}}],options:{
    axes:{payment_term_kind:{required:true,allowed_values:['single','to_age18','fixed_years']}},
    paymentChoices:[{axes:{payment_term_kind:'fixed_years'},ages:{10:[8]}},
    {axes:{payment_term_kind:'to_age18'},ages:{10:[8]}},{axes:{payment_term_kind:'single'},ages:{0:[8]}}]}});
  assert.equal(input('axis:payment_term_kind'),null);
  assert.equal(input('payment_period').value,'10');
  change('payment_period','10:to_age18');
  const post = await submit();
  assert.equal(post.payment_years,10);
  assert.equal(post.scenario_axes.payment_term_kind,'to_age18');
  change('payment_period',0);
  assert.equal((await submit()).scenario_axes.payment_term_kind,'single');
});

test('抵交后的累息利率范围、16 例外、214 累息及 363 现金参考',async () => {
  const options = {curve:true,dividendPolicy:policy,dividends:[...references,
    {id:'three',method:'accumulate',pay:5}]};
  const a = await page({id:214,options});
  a.change('dividend_option','offset');
  assert.equal(a.input('dividend_scenario_id'),null);
  assert.equal((await a.submit()).dividend_scenario_id,'three');
  a.change('accumulation_rate','custom');
  a.change('custom_rate','101');
  assert.ok(!a.input('custom_rate').checkValidity());
  a.change('custom_rate','0');
  assert.equal((await a.submit()).accumulation_rate,0);
  const b = await page({id:16,options:{...options,dividendPolicy:{...policy,methods:policy.methods.filter(m=>m.id!=='accumulate')}}});
  assert.equal(b.query('[value="accumulate"]'),null);
  b.change('dividend_option','offset');
  assert.equal(b.input('accumulation_rate'),null);
  assert.equal((await b.submit()).accumulation_rate,undefined);
  for (const id of [360,363]) {
    const c = await page({id,options:{...options,dividends:references}});
    c.change('dividend_option','offset');
    c.change('accumulation_rate','1.75');
    assert.equal((await c.submit()).accumulation_rate,1.75);
    if (id === 363) {
      c.change('dividend_option','paid_up');
      assert.equal((await c.submit()).dividend_scenario_id,'one');
      assert.equal(c.input('curveMode'),null);
      assert.equal((await c.submit()).dividend_factor,100);
    }
  }
});

test('曲线默认 100%，累息支持两档和自定义，离开累息时不带出参数', async () => {
  const methods=policy.methods.map(m=>m.id==='accumulate'?{...m,rateMode:'assumption'}:m);
  const f=await page({options:{dividendPolicy:{...policy,methods},dividends:references,curve:true}});
  f.change('dividend_option','accumulate');
  assert.equal(f.input('curveMode'),null);
  assert.equal(f.input('accumulation_rate').value,'1.75');
  assert.equal((await f.submit()).dividend_factor,100);
  f.change('accumulation_rate','2');
  assert.equal((await f.submit()).accumulation_rate,2);
  f.change('accumulation_rate','custom');
  f.change('custom_rate','0');
  const zero=await f.submit();
  assert.equal(zero.accumulation_rate,0);
  assert.equal(zero.customRate,undefined);
  f.change('dividend_option','cash');
  assert.equal(f.input('custom_rate'),null);
  assert.equal((await f.submit()).accumulation_rate,undefined);
});

test('明示和反推的累息基准只读，提交时不携带手填利率',async()=>{
  for (const rateMode of ['implied','disclosed']) {
    const methods=policy.methods.map(m=>m.id==='accumulate'?{...m,rateMode,rate:rateMode==='disclosed'?2:1.75}:m);
    const f=await page({options:{dividendPolicy:{...policy,methods},dividends:references,curve:true}});
    f.change('dividend_option','accumulate');
    assert.equal((await f.submit()).accumulation_rate,undefined);
    assert.equal(f.input('accumulation_rate'),null);
    assert.equal(f.input('custom_rate'),null);
    assert.equal(f.query('[data-rate-mode] strong').textContent,rateMode==='disclosed'?'2%':'1.75%');
    f.change('dividend_option','cash');
    assert.equal(f.query('[data-rate-mode]'),null);
  }
});

test('年度演示表编号不能作为现价表条件提交，界面不展示红利说明',async()=>{
  const result={...scenario,curve:{factor:100},dividendMethod:{quote:'条款摘录样例',rate:2},tables:[
    {...table,table_key:'annual',footnote_text:[{kind:'method_assumption',text:'合同默认累积生息。'}]}]};
  const f=await page({options:{dividendPolicy:policy,dividends:references,curve:true},
    response:{case:result,table_keys:['annual']}});
  await f.submit();
  assert.equal(f.input('table_key'),null);
  assert.doesNotMatch(f.query('#workspace').textContent,/合同默认累积生息|条款摘录样例|说明书参考案例|参考说明书中|100% 代表/);
  assert.equal((await f.submit()).table_key,undefined);
});
test('只在返回多张可选现价表且缺少选表条件时显示选项',async()=>{
  for(const [keys,missing,show] of [
    [['A','A'],['table_key'],false],[['A','B'],[],false],[['A','B'],['table_key'],true]
  ]){
    const f=await page({response:{table_keys:keys,missing}});
    await f.submit();
    assert.equal(!!f.input('table_key'),show);
    if(show){
      f.change('table_key','B');
      assert.equal((await f.submit()).table_key,'B');
    }
  }
});
