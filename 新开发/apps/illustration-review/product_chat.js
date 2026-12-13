/* The page supplies the selected edition and only conditions already submitted or archived. */
(() => {
  const labels = {search_products:'查找产品', get_product:'读取产品条件',read_insurance_evidence:'查阅同版依据',
    query_insurance_years:'查询年度利益',calculate_insurance_premium:'核算保费',full_illustration:'生成演示表',get_insurance_benefit_requirements:'核对给付条件',calculate_insurance_benefits:'核算已登记给付'};
  const dialog = document.createElement('dialog');
  dialog.id='product-chat';
  dialog.setAttribute('aria-label','保险产品问答');
  dialog.innerHTML = '<header><div><small id="chat-version"></small><h2></h2></div><button type="button" aria-label="关闭问答">×</button></header>'+
    '<div class="context"></div><section aria-label="对话历史"></section><p role="status"></p><div class="draft"></div>'+
    '<form><div class="chat-tools"><button type="button" data-new>新会话</button><button type="button" data-refresh>恢复记录</button>'+
    '<button type="button" data-year>查询单年现价</button></div>'+
    '<label for="ask-text">你的问题</label><textarea id="ask-text" rows="3" maxlength="4000" placeholder="例如，第 5 年的现金价值是多少？"></textarea>'+
    '<div class="actions"><button type="button" data-stop hidden>停止生成</button><button type="submit">发送</button></div></form>';
  document.body.append(dialog);
  const q = s=>dialog.querySelector(s);
  const input=q('textarea'), status=q('[role=status]'), stop=q('[data-stop]'), history=q('section');
  let selection, cid, turn, generation=0, running=false, retry, annual=false;
  const lock = busy => {
    running=busy;
    for(const el of dialog.querySelectorAll('form button:not([data-stop]),textarea')) el.disabled=busy;
    stop.hidden=!busy || !turn;
  };
  const show = (role,text) => {
    const p=document.createElement('p');p.className=role;p.textContent=text;history.append(p);
    history.scrollTop=history.scrollHeight;
  };
  const setId = id => {
    cid=id;
    if (id) {
      localStorage.setItem(selection.key,id);
      localStorage.setItem(selection.last,id);
    } else {
      localStorage.removeItem(selection.key);
      localStorage.removeItem(selection.last);
    }
  };
  function display(t) {
    if(t.edition!==selection.edition || t.product_id!==selection.id) throw Error('会话产品或版次不同，请重新选择。');
    const prompt = t.message || (t.request_id === retry?.request_id ? retry.message : sessionStorage.getItem('ask:'+t.request_id));
    show('question',prompt || '未完成的历史问题');
    if(t.status==='completed') {
      show('answer',t.answer);
      const refs=(t.tool_receipts??[]).map(x=>labels[x.name]+(x.years?.length ? ' · 第 '+x.years.join('、')+' 年' : ''));
      if(refs.length) show('source','已调用 '+[...new Set(refs)].join(' / '));
      sessionStorage.removeItem('ask:'+t.request_id);
      const cash = selection.cash;
      if (cash && t.tool_receipts?.some(x=>x.name==='query_insurance_years')) {
        const a = document.createElement('a');
        a.href='/originals/'+cash.id+'.pdf';a.target='_blank';a.rel='noopener';
        a.textContent='核对本版现金价值表 ↗';history.append(a);
      }
    } else show('notice',t.status==='interrupted'?'本轮已停止，未替换上次已确认结果。':t.error?.message || '正在处理，可稍后恢复记录。');
  }
  const endpoint = () => '/api/insurance/conversations/'+encodeURIComponent(cid);
  async function checked(path,init={}) {
    const resp=await fetch(path,{...init,headers:{'Content-Type':'application/json','X-Product-Edition':selection.edition,...init.headers}});
    if(resp.headers.get('x-product-edition')!==selection.edition) throw Error('服务或版次已变更，请刷新页面。');
    if(!resp.ok) throw Error(({401:'会话凭证失效，请刷新网页。',404:'本浏览器无该会话，请新建会话。',409:'回合仍在处理，或版本已更新，请恢复记录。'})[resp.status]||'对话暂不可用，请恢复记录或重试。');
    return resp;
  }
  async function readFrames(resp,seq,onFrame) {
    const reader=resp.body.getReader(), decoder=new TextDecoder();
    let buffer='';
    for(;;) {
      const {value,done}=await reader.read();
      if(done) break;
      buffer+=decoder.decode(value,{stream:true});
      let end;
      while((end=buffer.indexOf('\n\n'))!==-1){
        const lines=buffer.slice(0,end).split('\n');buffer=buffer.slice(end+2);
        const data=lines.find(s=>s.startsWith('data: '));
        if(!data || seq!==generation) continue;
        const payload=JSON.parse(data.slice(6));
        onFrame(lines.find(s=>s.startsWith('event: '))?.slice(7) || payload.event,payload);
      }
    }
  }
  const progress = data => {
    const name=data.tool?.split('__').pop();
    if(labels[name]) status.textContent=labels[name]+'…';
  };
  async function restore(reconnect=true){
    const seq=++generation;
    if(!cid) {status.textContent='还没有可恢复的会话。';return;}
    lock(true);status.textContent='正在恢复…';
    try {
      const data=await (await checked(endpoint())).json();
      if(seq!==generation) return;
      history.replaceChildren();q('.draft').textContent='';
      for(const t of data.turns) display(t);
      if(!selection.inputs && data.turns.some(t=>t.status==='completed')) {
        q('.context').textContent='已恢复这款产品的上次会话。继续提问沿用会话中的已确认条件，修改投保条件后请重新出表。';
      }
      const active=data.turns.find(t=>t.status==='running');
      if(!active) {turn=null;retry=null;status.textContent='';return;}
      turn=active.turn_id;stop.hidden=false;
      if(!reconnect) {status.textContent='尚未完成，请稍后恢复。';return;}
      const resp=await checked(endpoint()+'/turns/'+encodeURIComponent(turn)+'/events');
      await readFrames(resp,seq,(type,v)=>{
        if(type==='message.delta') q('.draft').textContent+=v.delta;
        if(type==='tool.started') progress(v);
      });
      if(seq===generation) return restore(false);
    } catch(e){ if(seq===generation) status.textContent=e.message; }
    finally { if(seq===generation) lock(false); }
  }
  q('header button').onclick=()=>dialog.close();
  q('[data-refresh]').onclick=()=>restore();
  q('[data-new]').onclick=()=>{
    ++generation;setId(null);retry=null;turn=null;annual=false;history.replaceChildren();
    q('.draft').textContent='';status.textContent='';input.value='';input.focus();
  };
  q('[data-year]').onclick=()=>{annual=true;input.value='请查询第 1 年的现金价值和依据。';input.focus();input.setSelectionRange(5,6);};
  stop.onclick=async()=>{
    if(!turn) return;
    const seq=++generation;
    try {
      await checked(endpoint()+'/turns/'+encodeURIComponent(turn)+'/cancel',{method:'POST',body:'{}'});
      if(seq===generation) await restore(false);
    }catch(e){if(seq===generation){status.textContent=e.message;lock(false);}}
  };
  q('form').onsubmit=async e=>{
    e.preventDefault();
    const message=input.value.trim();
    if(!message||running) return;
    const seq=++generation;
    turn=null;lock(true);status.textContent='正在连接保险助手…';q('.draft').textContent='';
    if(!retry || retry.message!==message) retry={request_id:crypto.randomUUID(),message,product_id:selection.id,
      edition:selection.edition,conversation_id:cid,trial_conditions:selection.inputs,intent:annual?'year':'product'};
    let final;
    try{
      sessionStorage.setItem('ask:'+retry.request_id,message);
      const resp=await checked('/api/insurance/chat',{method:'POST',body:JSON.stringify(retry),headers:{Accept:'text/event-stream'}});
      await readFrames(resp,seq,(type,data)=>{
        if(type==='accepted'){setId(data.conversation_id);turn=data.turn_id;stop.hidden=false;}
        if(type==='progress') progress(data);
        if(type==='delta'){status.textContent='正在生成，等待同版结果确认…';q('.draft').textContent+=data.text;}
        if(type==='result') final=data.body;
      });
      if(seq!==generation) return;
      if(!final?.turn_id) throw Error(final?.message || '连接中断，请恢复记录或重试本轮。');
      setId(final.conversation_id);
      if(final.status==='running') return restore();
      display(final);retry=null;turn=null;annual=false;
      if(final.status==='completed') input.value='';
      status.textContent=final.status==='completed'?'':'未确认本次结果，可修改问题重试。';
    }catch(err){if(seq===generation) status.textContent=err.message;}
    finally{if(seq===generation){q('.draft').textContent=''; lock(false);}}
  };
  window.reviewChat=(target,p,edition,conditions)=>{
    const button=document.createElement('button');
    button.textContent='就这款产品提问 ↗';
    const note=document.createElement('span');
    note.textContent='依所选条件试算 · 在售情况请核对最新披露';
    target.replaceChildren(button,note);
    button.onclick=()=>{
      const {inputs,label}=conditions();
      const last='review-chat:'+edition+':'+p.id;
      const key=last+':'+JSON.stringify(inputs??{});
      if(key!==selection?.key){
        ++generation;retry=null;turn=null;annual=false;lock(false);
        input.value='';history.replaceChildren();q('.draft').textContent='';status.textContent='';
        selection={key,last,id:p.id,edition,inputs,cash:p.documents.find(d=>d.available && ['cash_value_table','cash_value','cash'].includes(d.type))};
        cid=localStorage.getItem(inputs?key:last);
      }
      q('h2').textContent=p.name;
      q('#chat-version').textContent=p.delivery.version+' · 产品 #'+p.id;
      q('.context').textContent=inputs?'本次条件 · '+label:'尚未带入投保条件。可先试算出表，再按该条件提问。';
      if(!dialog.open) dialog.showModal();
      if(cid && !running) restore();
      input.focus();
    };
  };
})();
