// Exercise the same public local review page as a reader, without using a production credential.
import {JSDOM} from 'jsdom';
import assert from 'node:assert/strict';
import {setTimeout as wait} from 'node:timers/promises';

export async function openForm(product,port){
const base = 'http://127.0.0.1:' + Number(process.argv[2] ?? '8766');
const get = async path => {
  const res = await fetch(base+path);
  assert.equal(res.status,200,path);
  return res.text();
};
const [html,script] = await Promise.all([get('/'),get('/app.js')]);
const run = new (Object.getPrototypeOf(async function(){}).constructor)(
  'document','history','location','FormData','fetch','setTimeout','clearTimeout', script);
const dom = new JSDOM(html,{url:base+'/?product='+product+'&mode=archive'});
const w=dom.window;
w.HTMLElement.prototype.scrollIntoView = ()=>{};
w.HTMLDialogElement.prototype.showModal = function(){this.open=true;};
const calls = [];
const load = async (url, init) => {
  const r = await fetch(new URL(url,base),init);
  if (!r.ok) throw new Error('Request failed '+url+' '+r.status);
  if (url==='/api/trial/'+product && init?.body) {
    const data=await r.clone().json();
    calls.push({input:JSON.parse(init.body),years:data.case.tables[0].rows.length,display:data.case.publication_status});
  }
  return r;
};
const q = sel=>w.document.querySelector(sel);
const text = sel=>q(sel).textContent;
const all = sel=>[...w.document.querySelectorAll(sel)];
const field = name=>q('[name="'+name+'"]');
const change = (el,v)=>{
  el.value=String(v);
  assert.equal(el.value,String(v));
  for(const e of ['input','change']) el.dispatchEvent(new w.Event(e,{bubbles:true}));
};
const until = async predicate=>{
  for(let i=0;i<1200;i++){ if(predicate())return; await wait(50); }
  throw new Error(text('#workspace').slice(0,560));
};
await run(w.document,w.history,w.location,w.FormData,load,setTimeout,clearTimeout);
  return {base,w,calls,q,text,all,field,change,until};
}
