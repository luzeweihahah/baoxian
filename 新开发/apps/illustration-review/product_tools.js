/* Only the selected product's verified sources and registered benefit schema are used. */
(() => {
  const labels={normal:'合同处于正常状态',basic:'基本保险金额（元）',year:'保单年度',term:'保险期间（年）',
    normal_death:'身故给付',normal_survival:'生存给付',normal_maturity:'满期给付',
    guaranteed_cash:'保证现金价值',normal_cumulative_survival:'累计生存给付',
    age:'投保年龄',sex:'性别',payment_years:'交费期间',premium:'保险费（元）',cash_value:'现金价值（元）',
    calculated:'已计算',not_applicable:'本情景不适用',missing_input:'待补事实',unverified:'当前依据不足'};
  const title=k=>labels[k]??k;
  function node(tag,text,cls){
    const el=document.createElement(tag);
    if(text!=null) el.textContent=text;
    if(cls)el.className=cls;
    return el;
  }
  function action(label,handler) {
    const button=node('button',label);
    button.type='button';
    button.onclick=async()=>{
      button.disabled=true;
      try{await handler();}
      catch(e){button.parentElement?.append(node('p',e.message,'note'));}
      finally{button.disabled=false;}
    };
    return button;
  }
  window.productTools=(root,product,fetchPage)=>{
    const base='/api/trial/'+product.id;
    async function read(path,data) {
      const response=await fetchPage(base+path,data?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)}:undefined);
      const value=await response.json();
      if(!response.ok)throw Error(value.message||'请核对产品条件或重新打开本版目录。');
      return value;
    }
    const source=node('div',null,'product-sources');
    const contract=node('div',null,'product-contract');
    const panels=node('div',null,'product-actions');
    root.append(panels,source,contract);
    async function list(offset=0) {
      source.replaceChildren(node('p','正在读取同版目录…'));
      const data=await read('/sources?limit=8&offset='+offset);
      const bar=node('div',null,'product-actions');
      bar.append(node('strong','证据目录 · 共 '+data.total+' 项'));
      if(offset>0)bar.append(action('上一页',()=>list(offset-8)));
      if(data.next_offset!=null)bar.append(action('下一页',()=>list(data.next_offset)));
      bar.append(action('收起',()=>source.replaceChildren()));
      source.replaceChildren(bar);
      const refs=node('div',null,'proof-body');
      const items=node('div',null,'product-actions');
      source.append(items,refs);
      let selected=0;
      async function detail(item,start=0) {
        const current=++selected;
        const info=await read('/sources?formula_id='+item.formula_id+'&limit=3&offset='+start);
        if(current!==selected)return;
        refs.replaceChildren(node('strong',item.title||'同版依据'));
        if(!info.total)refs.append(node('p','缺少可定位的原文，不能作为已核条件。'));
        for(const ref of info.references){
          const doc=ref.source.document_id??ref.citation.document_id??item.document_id;
          const quote=ref.citation.quote??ref.citation.text;
          const entry=node('article');
          if(quote)entry.append(node('p',quote));
          if(ref.citation.formula)entry.append(node('p',ref.citation.formula,'method'));
          if(doc && product.documents.some(d=>d.available&&d.id===doc)){
            const link=node('a','原件 #'+doc+(ref.page?' · 第 '+ref.page+' 页':'')+' ↗');
            link.href='/originals/'+doc+'.pdf'+(ref.page?'#page='+ref.page:'');
            link.target='_blank';link.rel='noopener';entry.append(link);
          }else entry.append(node('p','未找到本版可访问的原件。'));
          refs.append(entry);
        }
        if(start>0)refs.append(action('上一组引用',()=>detail(item,start-3)));
        if(info.next_offset!=null)refs.append(action('更多引用',()=>detail(item,info.next_offset)));
      }
      for(const item of data.formulas)items.append(action('#'+item.formula_id+' '+(item.title||'依据'),()=>detail(item)));
    }
    panels.append(action('查看公式与原文',async()=>{
      if(source.childElementCount){source.replaceChildren();return;}
      try{await list();}catch(e){source.replaceChildren(node('p',e.message));}
    }));
    if(product.delivery?.capabilities?.benefits==='not_offered'){
      panels.append(node('span','本版未登记独立合同给付核算。','method'));
      return;
    }
    async function benefits(){
      if(contract.childElementCount){contract.replaceChildren();return;}
      const data=await read('/requirements');
      if(!data.groups.length){
        contract.append(node('p','当前版次没有可执行给付登记。'));return;
      }
      const form=node('form'),select=node('select'),options=node('div',null,'fields'),result=node('div',null,'proof-body');
      form.append(node('p','按已确认的合同事实严格核算。只填已知条件，未确定的事实留空；结果为该责任的试算。','method'));
      for(const group of data.groups)select.add(new Option(title(group.group_key),group.group_key));
      select.setAttribute('aria-label','给付责任');
      form.append(select,options,node('button','严格核算'),result);
      contract.append(form);
      function render(){
        options.replaceChildren();result.replaceChildren();
        const group=data.groups.find(g=>g.group_key===select.value);
        const fields=new Map();
        for(const rule of [...group.components,group.settlement]){
          for(const branch of rule?.branches??[])for(const field of [...branch.condition_facts,...branch.amount_facts])
            fields.set(field.key,field.type);
        }
        for(const [key,type] of fields) {
          const label=node('label',title(key));
          const input=node(type==='boolean'?'select':'input');input.name=key;input.dataset.kind=type;
          if(type==='boolean'){
            for(const [v,t] of [['','未确认'],['true','是'],['false','否']])input.add(new Option(t,v));
          }else if(type==='integer'){input.type='number';input.step=1;}
          else input.placeholder=type==='decimal'?'十进制数值':'填写已知事实';
          label.append(input);options.append(label);
        }
      }
      select.onchange=render;render();
      form.oninput=()=>result.replaceChildren();
      form.onsubmit=async e=>{
        e.preventDefault();e.stopPropagation();
        const facts=Object.create(null);
        for(const input of options.querySelectorAll('[name]')){
          const v=input.value.trim(),type=input.dataset.kind;
          if(v!=='')facts[input.name]=type==='boolean'?v==='true':type==='integer'?Number(v):v;
        }
        const scope=select.value;
        const submit=form.querySelector('button');submit.disabled=true;
        form.querySelectorAll('input,select').forEach(el=>el.disabled=true);
        try{
          const response=await read('/benefits',{mode:'strict',group_keys:[scope],facts});
          const group=response.groups.find(g=>g.group_key===scope);
          result.replaceChildren();
          if(!group){result.append(node('p','无可核算的责任登记。'));return;}
          for(const part of [group.settlement,...group.components]){
            const missing=(part.missing_inputs??[]).map(title);
            result.append(node('p',(part===group.settlement?'结算':part.result_key)+' · '+title(part.status)+
              (part.amount!=null?' '+part.amount+' 元':'')+(missing.length?'，请补充 '+missing.join('、'):'')+
              (part.reason?' · '+part.reason:'')));
          }
        }catch(error){result.replaceChildren(node('p',error.message));}
        finally{submit.disabled=false;form.querySelectorAll('input,select').forEach(el=>el.disabled=false);}
      };
    }
    panels.append(action('合同给付试算',benefits));
  };
})();
