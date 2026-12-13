import {readFileSync} from 'node:fs'
import {strict as assert} from 'node:assert'
import {JSDOM,VirtualConsole} from 'jsdom'
const file=name=>new URL('../../.runtime/dividend-basis-lab/'+name,import.meta.url)
const read=name=>JSON.parse(readFileSync(file(name),'utf8'))
const vc=new VirtualConsole()
const errors=[]
vc.on('jsdomError',err=>errors.push(err.message))
const dom=new JSDOM(readFileSync(file('16款年度红利基准对照.html'),'utf8'),{runScripts:'dangerously',virtualConsole:vc})
const w=dom.window
const find=id=>w.document.getElementById(id)
function change(id,value){
 const field=find(id)
 field.value=String(value)
 assert.equal(field.value,String(value),id)
 field.dispatchEvent(new w.Event(id==='premium'?'input':'change'))
 assert.deepEqual(errors,[])
}
assert.deepEqual(errors,[])
assert.equal(find('product').options.length,16)
const first=()=>Array.from(find('annual').querySelectorAll('tbody tr:first-child td:not(:first-child)'),td=>Number(td.textContent.replaceAll(',','')))
assert.deepEqual(first(),[945,777,651,441])
change('premium',0)
assert.ok(find('result').hidden)
change('premium',200000)
assert.deepEqual(first(),[1890,1554,1302,882])
change('year',10)
assert.ok(find('trace').textContent.includes('第 10 年'))
find('showChecks').click()
assert.ok(!find('checks').hidden)
assert.equal(find('summary').querySelectorAll('tbody tr').length,16)
find('showDetail').click()
let points=0,cases=0
for(const j of read('cases.json')){
 const key=j.key
 const orig=read(key+'.actual.json')
 const second=j.family==='reserve'?read(key+'.bounded.json'):[]
 const actual=new Map([...second,...orig].map(r=>[r.id,r.output]))
 change('product',j.pid)
 for(const c of j.cases){
  if(find('sex').value!==c.sex)change('sex',c.sex)
  if(find('age').value!==String(c.age))change('age',c.age)
  if(find('term').value!==c.term)change('term',c.term)
  change('premium',c.premium)
  const idx=Array.from(find('annual').querySelectorAll('th'),th=>th.textContent).indexOf(c.pay===1?'趸交':c.pay+' 年交')
  assert.ok(idx>0,j.pid+' '+c.id)
  const values=actual.get(c.id)[j.columns[1]]
  const rows=Array.from(find('annual').querySelectorAll('tbody tr'))
  for(const [y,row] of rows.entries()){
   const expected=values[y]-(j.family==='amount_cum' && y>0?values[y-1]:0)
   const shown=Number(row.cells[idx].textContent.replaceAll(',',''))
   assert.ok(Math.abs(shown-expected)<0.005001,[j.pid,c.id,y+1,shown,expected].join(' '))
   points++
  }
  assert.equal(rows.length,actual.get(c.id)[j.columns[1]].filter(x=>typeof x==='number' && x>=0).length,j.pid+' '+c.id)
  cases++
 }
}
assert.equal(cases,246)
assert.equal(points,13992)
console.log('Verified UI',cases,points)
dom.window.close()
