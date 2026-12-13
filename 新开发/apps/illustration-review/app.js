const query = (selector) => document.querySelector(selector);
const escape = (value) => String(value ?? '').replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const formatNumber = (value, preserveDecimals = false) => String(value).replace(/^(-?)(\d+)(\.\d+)?$/, (_, sign, whole, fraction) =>
  sign + whole.replace(/\B(?=(\d{3})+(?!\d))/g, ',') + ((preserveDecimals ? fraction : fraction?.replace(/0+$/, '').replace(/\.$/, '')) ?? ''));
const documentTypes = {prospectus: '产品说明书', brochure: '产品说明书', clause: '保险条款', rate_table: '费率表', cash_value_table: '现金价值表', cash_value: '现金价值表', premium_rate:'费率表'};
const statusNames = {estimated:'演示值',complete:'完整', partial:'部分可用', ok:'通过', unverified:'待核', missing_input:'缺项', missing_source:'缺原件输入', unavailable:'暂无', unresolved:'未决', not_applicable:'不适用', calculated:'计算值', valid_zero:'有效零值', original:'演示值', blank:'原表空白',matched_at_source_precision:'计算值',approximate_display:'计算值'};
const reasons = {
  display_rounding_rule_unverified:'该年度展示精度的处理规则尚未核定。',
  source_integer_rounding_mode_unverified:'原件金额的取整规则尚未核定。',
  display_amount_differs_from_original:'按说明书的展示精度对齐后，金额仍与原表有差异。',
  bound_metric_unavailable:'当前年度或投保条件缺少该指标的可用数值。',
  mapping_fact_unavailable:'该给付公式需要的事实或原生系数未齐。',
  '265_addition_schedule_or_total_semantics_not_yet_bound':'增额给付或其合计列的执行绑定尚未完成。',
  component_unavailable:'组成合计的至少一列缺少可用金额。',
  published_annual_cash_missing:'说明书未披露该年度的现金红利。',
  cumulative_addition_chain_incomplete:'之前年度的增额输入缺失，无法继续计算累计增额。',
  'Case2 cash accumulation annual/cumulative source retained; interest rule not verified for personalised calculation':'案例2可查看原表当年及累计现金，个性化累息规则尚未核定。',
  cash_or_purchase_rate_unavailable:'缺当年现金红利或交清增额的适用净费率。',
  accumulation_rule_unverified:'未核定同版累息所需的利率、基数或入账时点。',
  independent_traffic_accident_requires_verified_claim_and_18_80_anniversary_boundaries_not_survival_income:'该列属于说明书的独立交通事故情景，常规生存场景缺少该情景的适用输入。',
  addition_cash_or_cumulative_addition_unavailable:'缺适用的增额现价或累计增额。',
  '265_year_end_uncollected_event_cash_and_minor_limit_require_verified_mapping':'该给付所依赖的年末未领取现金或未成年限额仍待核。',
  'Cash/accumulation rule unavailable for calculation; same reviewed scenario publishes actual source values':'原表披露的年度可直接查看金额，其余年度缺少现金红利和累息规则。',
  accumulated_cash_chain_incomplete:'之前年度现金输入缺失，累计链中断。',
  paired_source_amount_unavailable:'对应主险或附险在本年度缺少可用的保证给付或现金价值。',
  paired_critical_illness_inputs_missing:'缺同年度的主险、附险身故金额或附险基本保额，无法计算重疾保障。',
  cumulative_cash_chain_incomplete:'之前年度现金输入缺失，累计链中断。',
  direct_addition_conditions_outside_registered_scope:'新条件超出本说明书增额场景的适用范围。',
  fixed_cash_conditions_outside_registered_scope:'新条件超出本说明书交清增额场景的适用范围。',
  cash_method_conditions_outside_registered_scope:'新条件超出本说明书现金红利场景的适用范围。',
  direct_addition_source_edition_mismatch:'该条件选中的原生表与已登记增额场景的来源版次不匹配。',
  fixed_cash_source_edition_mismatch:'该条件选中的原生表与已登记交清增额场景的来源版次不匹配。',
  cash_method_source_edition_mismatch:'该条件选中的原生表与已登记现金红利场景的来源版次不匹配。',
  'new_condition_main_contract_demonstration_death_amount_missing;original_case_disclosed_combined_amount_retained_in_original':'缺适用于本条件的主险演示身故金额。',
  original_guarantee_dividend_dash_not_disclosed_zero:'说明书这里用短横线表示，原件没有披露数值。',
  'main_contract_demonstration_guaranteed_death_and_cash_missing;original_dignity_disclosure_retained_in_original':'缺主险保证身故和现金价值输入。',
  '23_minor_death_aggregate_limit_unverified':'该条件涉及未成年身故总限额，演示所需口径待核。',
  'Original death amount retained; cash and next-day benefit timing for personalised published death column not fully evidenced':'个性化出版身故列的现价及次日给付时点尚未核定。',
};
const axisLabels = {annuity_start_age:'起领年龄', receipt_age:'起领年龄', annuity_frequency:'给付频率', receipt_frequency:'领取频率',
  annuity_first:'首次领取方式', coverage:'保障期限', coverage_to_age:'保至年龄', term_age:'期满年龄', education_end_age:'教育金终止年龄',
  responsibility:'责任', plan:'方案', care_frequency:'护理频率', main_basic_amount:'主险基本保额', optional_disability:'可选全残责任', payment_term_kind:'缴费期间类型'};
const optionNames = {annual:'年领', monthly:'月领', whole_life:'终身', retirement_age:'退休年龄起领', after_cooling_off:'犹豫期后起领',
  true:'是', false:'否', fixed_years:'按固定年数交费', to_age18:'交至18岁', single:'趸交'};
const dividendNames = {cash:'现金领取', paid_up:'购买交清增额保险', addition:'新增保额', accumulate:'累积生息', offset:'抵交保险费'};
const issues = {rate_unavailable:'该组合没有匹配的同版费率。请检查年龄、交费期间及保障期限，可对照费率原件。',
  rate_ambiguous:'该组合对应多份费率，请补齐产品所需条件。',
  cash_value_unavailable:'没有匹配的同版现金价值输入。',
  scenario_axis_missing:'该产品需要补填专属条件。',
  scenario_axis_native_value_unavailable:'所选专属条件在本投保组合下没有对应的原生数值。',
  scenario_axis_standard_axis_unsupported:'该产品按登记的到龄或终身规则计算，请清空保障年数后重试。',
  needs_conditions:'当前条件不足以完整出表。', scenario_axis_unavailable:'产品未支持所选条件选项。'};
const state = {catalog:[], filter:'all', product:null, caseIndex:0, tableIndex:0, onlyMissing:false, request:0,
  mode:'live', trialDirty:false, sessions:new Map(), trial:null, draft:null, options:null, optionsError:null, busy:false, term:null, termRequest:0, termTimer:null};

let edition = '';
async function fetchPage(path,init) {
  const response = await fetch(path,edition ? {...init,headers:{...init?.headers,'X-Product-Edition':edition}} : init);
  const tag = response.headers?.get('X-Product-Edition') || response.headers?.get('X-Candidate-Edition');
  if (edition && (response.status===409 || tag !== edition)) throw new Error('产品版次已变更，请刷新页面重新选择。');
  if (tag) edition = tag;
  return response;
}
async function load(path) {
  const response = await fetchPage(path);
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

function matchesProduct(p,term) {
  if (!term) return true;
  if (/^[0-9]+$/.test(term) || /^[0-9a-f]{8}-/i.test(term))
    return String(p.id) === term || String(p.source_id ?? '').toLowerCase() === term;
  return [p.name, p.company].some(s => s?.toLocaleLowerCase().includes(term));
}

function renderCatalog() {
  const term = query('#search').value.trim().toLocaleLowerCase().replace(/^#\s*(?=\S)/, '');
  const matches = state.catalog.filter((p) => matchesProduct(p,term) && (
    state.filter === 'all' || (state.filter === 'full' && !p.partial) ||
    (state.filter === 'partial' && p.partial)));
  query('#catalog-count').textContent = `${matches.length} / ${state.catalog.length} 款`;
  query('#products').innerHTML = matches.map((p) => `<button class="product" data-product="${p.id}" aria-current="${state.product?.id === p.id}">
    <span class="product-id">#${p.id}</span><span><span class="product-name">${escape(p.name)}</span>
    <span class="product-status">${p.cases} 个演示存档 · 可自填试算</span></span></button>`).join('') || '<p class="empty">没有匹配产品</p>';
}

function conditionLabel(caseData) {
  const c = caseData.conditions ?? {};
  const result = [];
  if (c.age != null) result.push(`${c.age} 岁`);
  if (c.sex) result.push(({male:'男', female:'女'})[c.sex] ?? c.sex);
  if (c.payment_mode === 'single' || c.single_premium != null) result.push('一次性交清');
  else if (c.payment_years != null) result.push(paymentLabel(c.payment_years));
  if (c.single_premium != null) result.push(`趸交保费 ${formatNumber(c.single_premium)} 元`);
  if (c.annual_premium != null) result.push(`年交 ${formatNumber(c.annual_premium)} 元`);
  if (c.basic_amount != null) result.push(`基本保额 ${formatNumber(c.basic_amount)} 元`);
  if (c.coverage_years != null) result.push(`保 ${c.coverage_years} 年`);
  if(c.plan_label) result.push(c.plan_label);
  const info = caseData.dividendMethod;
  const method = info?.label ?? methodLabel(caseData.dividend_option ?? c.dividend_option ?? c.dividend_method);
  if (method) result.push(info?.distribution ? `${info.distribution} · ${method}` : method);
  if (caseData.curve?.factor != null) result.push(`分红假设 ${caseData.curve.factor}%`);
  if (info?.rate != null) {
    const label = {implied:'推算年累息率',disclosed:'演示年累息率',assumption:'年累息率假设'}[info.rateMode] ?? '年累息率';
    result.push(`${label} ${formatNumber(info.rate)}%`);
  }
  return result.join(' · ') || '存档投保条件';
}

function originalLink(caseData, ref, page, label) {
  const id = caseData.sources?.[ref]?.document_id ?? (!ref || ref === 'brochure' ?
    state.product.documents.find((d) => d.type === 'prospectus')?.id : null);
  return pdfLink(id,page,label);
}

function allDocuments() {
  return [...new Map([...state.product.documents,...(state.mode === 'live' ? state.trial?.documents ?? [] : [])].map((d) => [d.id,d])).values()];
}

function pdfLink(id,page,label) {
  const document = allDocuments().find((d) => d.id === id);
  if (!document?.available) return '';
  const anchor = Number.isInteger(Number(page)) && Number(page) > 0 ? `#page=${Number(page)}` : '';
  return `<a href="/originals/${id}.pdf${anchor}" target="_blank" rel="noopener">${escape(label ?? (documentTypes[document.type] ?? '查看 PDF'))}</a>`;
}

function tableName(table, index) {
  return table.title || `演示表 ${index + 1}`;
}

function headerPath(column) {
  const tidy = (s) => String(s).replace(/\s+/g,'').replace(/[（(](?:单位[：:]?)?元[）)]/g,'').replace(/单位[：:]?元/g,'');
  const path = (column.headers?.length ? column.headers : String(column.label ?? '').split(/[／/]/)).map(tidy).filter(Boolean);
  return path.length ? path : [tidy(column.label)];
}

function headerRows(columns,hasYearColumn) {
  const paths = columns.map(headerPath);
  if (!hasYearColumn) paths.unshift(['保单年']);
  const depth = Math.max(...paths.map(p => p.length));
  return Array.from({length:depth},(_,level) => {
    const cells = [];
    for (let start=0; start<paths.length;) {
      const path = paths[start];
      if (level >= path.length) {start++; continue;}
      const group = level + 1 < path.length;
      let end = start+1;
      while (group && end<paths.length && paths[end].length>level+1 &&
             path.slice(0,level+1).every((part,i) => paths[end][i] === part)) end++;
      cells.push(`<th scope="${group?'colgroup':'col'}" colspan="${end-start}" rowspan="${group?1:depth-level}"${start===0 && !group?' class="year"':''}>${escape(path[level])}</th>`);
      start=end;
    }
    return '<tr>'+cells.join('')+'</tr>';
  }).join('');
}

function active() {
  const caseData = state.mode === 'live' ? state.trial?.case : state.product.scenarios[state.caseIndex];
  if (!caseData) return [];
  return [caseData, caseData.tables[state.tableIndex]];
}

function numbers(name, label, value, {required = false, angle = 'integer'} = {}) {
  const amount = angle === 'money';
  return `<label>${label}<input name="${name}" ${amount ? 'type="text" inputmode="decimal" maxlength="28"' :
    `type="number" min="${name === 'age' ? 0 : 1}" max="130" step="1"`} value="${escape(value)}" ${required ? 'required' : ''}></label>`;
}

function choice(name, label, options, selected, required = false) {
  return `<label>${escape(label)}<select name="${name}" ${required ? 'required' : ''}>${options.map(([value, text]) =>
    `<option value="${escape(value)}" ${String(value) === String(selected ?? '') ? 'selected' : ''}>${escape(text)}</option>`).join('')}</select></label>`;
}

function resolvedChoice(name,label,items,value,placeholder='请选择') {
  if (items.length !== 1) {
    const options = items.some(([key]) => key === value) ? items : [['',placeholder],...items];
    return choice(name,label,options,value,true);
  }
  const [[key,text]] = items;
  return `<div class="term-fixed"><span>${escape(label)} · 已确定</span><strong>${escape(text)}</strong><input type="hidden" name="${escape(name)}" value="${escape(key)}"></div>`;
}

function paymentLabel(years) {
  return Number(years) === 0 ? '一次性交清' : `${years}年交`;
}

// 同一交费期可有多个保障期间。这里取并集，选定后再由期限接口核定保障期间。
function paymentPeriods(draft) {
  const axes = {...draft.scenario_axes,sex:draft.sex,care_max_years:draft.care_max_years};
  const periods = new Map();
  for (const {axes:row={},ages} of state.options.paymentChoices ?? []) {
    const matches = Object.entries(row).every(([key,value]) =>
      ['coverage_years','payment_term_kind'].includes(key) || axes[key] == null || axes[key] === '' ||
      String(value) === String(axes[key]));
    if (!matches) continue;
    for (const [key,validAges] of Object.entries(ages ?? {})) {
      const years = Number(key);
      if (!Number.isInteger(years) || years < 0 || !validAges.length ||
          (draft.age != null && !validAges.includes(draft.age))) continue;
      const kind = row.payment_term_kind;
      const toAge = kind === 'to_age18';
      const id = toAge ? `${key}:to_age18` : key;
      const label = toAge ? `交至18岁（${years}年）` : paymentLabel(years);
      periods.set(id,{id,years,kind,label});
    }
  }
  return [...periods.values()].sort((a,b) => a.years-b.years || a.id.localeCompare(b.id));
}

function paymentId(draft) {
  if (draft.payment_mode === 'single') return '0';
  if (draft.payment_years == null) return '';
  const suffix = draft.scenario_axes?.payment_term_kind === 'to_age18' ? ':to_age18' : '';
  return `${draft.payment_years}${suffix}`;
}

function applyPayment(draft,id) {
  const periods = paymentPeriods(draft);
  const selected = periods.find(p => p.id === id) ?? (periods.length === 1 ? periods[0] : null);
  delete draft.payment_years;
  delete draft.payment_mode;
  delete draft.scenario_axes.payment_term_kind;
  if (selected) {
    const single = selected.years === 0;
    draft.payment_mode = single ? 'single' : 'annual';
    if (!single) draft.payment_years = selected.years;
    if (selected.kind != null) draft.scenario_axes.payment_term_kind = selected.kind;
    if (draft.amountField !== 'basic_amount') draft.amountField = single ? 'single_premium' : 'annual_premium';
  }
  return periods;
}

function paymentControl(draft,periods) {
  const message = state.options.paymentChoices?.length ?
    '当前条件没有可选费率，请核对年龄、性别及产品条件。' : '本产品暂无可选费率，请对照费率原件。';
  return resolvedChoice('payment_period','交费期间',periods.map(p => [p.id,p.label]),paymentId(draft),
    periods.length ? '请选择交费期间' : '暂无可选费率') +
    (periods.length ? '' : `<small role="status">${message}</small>`);
}

function amountControl(draft) {
  const premium = draft.payment_mode === 'single' ? ['single_premium','趸交保费'] : ['annual_premium','年交保费'];
  return choice('amountField','试算金额类型',[premium,['basic_amount','基本保额']],draft.amountField,true);
}

function methodFor(id,policy=state.options?.dividendPolicy) {
  return policy?.distribution === '现金红利' && id === 'addition' ? 'paid_up' : id;
}

function methodLabel(id) {
  const method = methodFor(id);
  return state.options?.dividendPolicy?.methods.find(m => m.id === method)?.label ?? dividendNames[method];
}

function ratePolicy(method) {
  if (!['accumulate','offset'].includes(method)) return null;
  return state.options?.dividendPolicy?.methods.find(m => m.id === 'accumulate') ?? null;
}

function hasRateInput(method) {
  const rule = ratePolicy(method);
  return !!rule && rule.rate == null && rule.rateMode === 'assumption';
}

function referenceCases(method) {
  const entries = state.options.dividends ?? [];
  if (!method) return entries;
  const referenceMethod = state.product.id === 363 && method === 'paid_up' ? 'cash'
    : method === 'offset' ? 'accumulate' : method;
  const matched = entries.filter(v => methodFor(v.method) === referenceMethod);
  if (matched.length) return matched;
  // 实现方式和来源场景分开。没有同方式案例时优先使用披露年度现金的案例。
  const cash = entries.filter(v => ['cash','accumulate'].includes(v.method));
  return cash.length ? cash : entries;
}

function availableMethods(draft) {
  const single = draft.payment_mode === 'single' || draft.payment_years === 1;
  return (state.options.dividendPolicy?.methods ?? []).filter(m =>
    !single || !(m.requiresFuturePremium || m.id === 'offset'));
}

function applyDividend(draft,preferPayment=false) {
  const policy = state.options.dividendPolicy;
  const methods = availableMethods(draft);
  if (methods.length) {
    const requested = methodFor(draft.dividend_option);
    draft.dividend_option = methods.find(m => m.id === requested)?.id
      ?? methods.find(m => m.id === policy.default)?.id ?? methods[0].id;
  } else delete draft.dividend_option;
  if (!hasRateInput(draft.dividend_option)) delete draft.accumulation_rate;
  const cases = referenceCases(draft.dividend_option);
  const current = cases.find(v => v.id === draft.dividend_scenario_id);
  const pay = draft.payment_mode === 'single' ? 0 : draft.payment_years;
  const samePay = cases.find(v => v.pay === pay);
  const fallback = cases.find(v => v.id === state.options.defaultDividend) ?? cases[0];
  const selected = (preferPayment ? samePay : current) ?? current ?? samePay ?? fallback;
  draft.dividend_scenario_id = selected?.id ?? '';
  if (!hasRateInput(draft.dividend_option)) delete draft.customRate;
}

function rateControl(draft,current) {
  const rule = ratePolicy(current?.id);
  if (!rule) return '';
  if (rule.rate != null) {
    const label = rule.rateMode === 'implied' ? '演示年累息率（推算）' : '演示年累息率';
    return `<div class="term-fixed" data-rate-mode="${escape(rule.rateMode)}"><span>${label}</span><strong>${escape(formatNumber(rule.rate))}%</strong></div>`;
  }
  if (!hasRateInput(draft.dividend_option)) return '';
  const value = draft.accumulation_rate;
  const numberField = (key,label) => `<label>${label}<input type="number" name="${key}" min="0" max="100" step="any" ${key==='custom_rate'?'required':''} placeholder="0–100" value="${escape(value)}"></label>`;
  const presets = [['1.75','1.75%'], ['2','2%']];
  const custom = draft.customRate || (value!=null && ![2,1.75].includes(Number(value)));
  const selected = custom ? 'custom' : (value ?? presets[0][0]);
  return choice('accumulation_rate','年累息率假设',[...presets,['custom','自定义']],selected)
    + (custom ? numberField('custom_rate','自定义年累息率（%）') : '');
}

function dividendControls(draft) {
  const policy = state.options.dividendPolicy;
  const methods = availableMethods(draft);
  const current = methods.find(m => m.id === draft.dividend_option);
  const reference = referenceCases(draft.dividend_option);
  if (!policy && !reference.length) return '';
  const curve = state.options.curve && reference.length > 0;
  return `<fieldset class="trial-group"><legend>红利场景与假设</legend><div class="fields">
    ${policy ? `<div class="term-fixed"><span>红利分配方式</span><strong>${escape(policy.distribution)}</strong></div>` : ''}
    ${methods.length ? resolvedChoice('dividend_option','红利实现方式',methods.map(m => [m.id,m.label]),draft.dividend_option) : ''}
    ${rateControl(draft,current)}
    ${curve ? `<label>分红假设（%）<input type="number" name="dividend_factor" min="0" max="200" step="1" value="${escape(draft.dividend_factor ?? 100)}" required></label>` : ''}
    </div>
    </fieldset>`;
}

function draftFromArchive(restore=false) {
  const scenario = state.product.scenarios[state.caseIndex] ?? {};
  const c = state.options.native_amount ? scenario.trialInputs : (scenario.conditions ?? {});
  const amountField = c.single_premium != null ? 'single_premium' : c.annual_premium != null ? 'annual_premium' : 'basic_amount';
  const scenario_axes = Object.fromEntries(Object.entries(state.options.axes ?? {}).flatMap(([key,spec]) => {
    const allowed = spec.allowed_values ?? [];
    const value = allowed.length === 1 ? allowed[0] : c.scenario_axes?.[key];
    return value !== undefined && allowed.some(v => String(v) === String(value)) ? [[key,value]] : [];
  }));
  const draft = {age:c.age, sex:c.sex, payment_mode:amountField === 'single_premium' ? 'single' : c.payment_mode ?? 'annual',
    payment_years:c.payment_years, coverage_years:c.coverage_years, care_max_years:c.care_max_years,
    scenario_axes,
    dividend_scenario_id:scenario.curve?.referenceId ?? c.dividend_scenario_id ?? state.options.defaultDividend ?? '',
    dividend_option:(!restore && state.options.dividendPolicy?.default) || scenario.dividend_option || scenario.dividendMethod?.id || c.dividend_option || c.dividend_method,
    dividend_factor:restore ? scenario.curve?.factor ?? 100 : 100, amountField, amount:c[amountField],
    pair_enabled:state.product.id === 115, partner_basic_amount:state.product.id === 115 ? '100000' : ''};
  if (restore) draft.accumulation_rate = scenario.accumulation_rate ?? c.accumulation_rate ??
    (scenario.dividendMethod?.rateSource === '用户试算假设' ? scenario.dividendMethod.rate : undefined);
  const original = paymentId(draft);
  applyPayment(draft,original);
  if (original !== paymentId(draft)) delete draft.coverage_years;
  applyDividend(draft);
  return draft;
}

function rememberDraft() {
  const form = query('#trial-form');
  if (form && !state.busy) state.draft = captureTrialForm(form);
}

function markTrialChanged() {
  rememberDraft();
  if (!state.trial) return;
  state.trialDirty = true;
  const heading = query('#result-heading');
  if (heading) heading.textContent = '上次试算演示表';
  const chip = query('[data-result-chip]');
  if (chip) chip.textContent = '条件已修改';
  const status = query('#result-state');
  if (status) { status.textContent = '条件已修改，请重新试算出表。下表仍对应上次提交的条件。'; status.hidden = false; }
  const notice = query('.trial-notice');
  if (notice) notice.hidden = true;
}

function termControl(draft) {
  const plan = state.options?.terms?.[draft.scenario_axes?.plan];
  if (plan) {
    const label = plan.label ?? (plan.kind === 'whole_life' ? '终身' : plan.kind === 'to_age' ? '至 '+plan.age+' 岁' : plan.years+' 年');
    return state.options.axes.plan.label === '保障期间' ? '' : '<div class="term-fixed"><span>保障期间</span><strong>'+escape(label)+'</strong></div>';
  }
  // A reviewed whole-life contract is already known while the page links load.
  const t = state.term ?? (state.options?.contract?.kind === 'whole_life' ? {kind:'whole_life'} : null);
  const links = [...new Set((t?.sources ?? []).map((s) => pdfLink(s.document_id,s.page,
    `${({cash_values:'现价表',rates:'费率表',contract:'合同期限依据'})[s.kind] ?? '原件'}${s.page ? `第 ${s.page} 页` : ''} ↗`)).filter(Boolean))].join(' · ');
  const concluded = {fixed:t && `${t.years} 年`, to_age:t && `至 ${t.age} 岁（${t.years} 年）`, whole_life:'终身'}[t?.kind];
  if (concluded) return `<div class="term-fixed"><span>保障期间 · 已确定</span><strong>${escape(concluded)}</strong>${t.native_input && t.years ? `<input type="hidden" name="coverage_years" value="${t.years}">` : ''}${links ? `<small>${links}</small>` : `<small><a href="#originals">已登记的条款依据 ↓</a></small>`}</div>`;
  if (t?.choices?.length > 1) return `${choice('coverage_years','保障期间',[['','请选择'],...t.choices.map((n) => [n,`${n} 年`])],draft.coverage_years,true)}${links ? `<small>${links}</small>` : ''}`;
  return `${numbers('coverage_years','保障年数（如适用）',draft.coverage_years)}${t?.kind === 'source_horizon' ? `<small>现价表有连续 ${t.years} 年原格，合同期间仍待确认。${links}</small>` : ''}`;
}

function scheduleTerm() {
  if (state.options?.terms) return;
  clearTimeout(state.termTimer);
  const request = ++state.termRequest;
  const form = query('#trial-form');
  if (!form) return;
  const draft = captureTrialForm(form);
  state.draft = draft;
  const {age,sex,payment_years,payment_mode,care_max_years,scenario_axes} = draft;
  if (age == null || !sex || !payment_mode) return;
  const product = state.product.id;
  const coords = {age,sex,scenario_axes,care_max_years};
  if (payment_mode === 'single') coords.payment_mode = 'single';
  else { coords.payment_years = payment_years; if (payment_mode) coords.payment_mode = payment_mode; }
  state.termTimer = setTimeout(async () => {
    try {
      const response = await fetchPage(`/api/trial/${product}/term`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(coords)});
      const term = await response.json();
      if (!response.ok || state.product.id !== product || state.mode !== 'live' || state.termRequest !== request || state.busy) return;
      state.term = term;
      if (['fixed','to_age','whole_life'].includes(term.kind)) {
        delete state.draft.coverage_years;
        if (term.native_input) state.draft.coverage_years = term.years;
      } else if (term.choices?.length && !term.choices.includes(state.draft.coverage_years)) delete state.draft.coverage_years;
      const target = query('#term-field');
      if (target) target.innerHTML = termControl(state.draft);
    } catch { /* The calculation endpoint performs the same check when submitted. */ }
  },250);
}

function trialForm() {
  if (state.optionsError) return `<p class="trial-note" role="status">${escape(state.optionsError)}</p>`;
  if (!state.options) return '<p class="trial-note" role="status">正在读取可选试算条件…</p>';
  const d = state.draft;
  const periods = applyPayment(d,paymentId(d));
  applyDividend(d);
  const axes = Object.entries(state.options.axes ?? {}).map(([key, spec]) => {
    if (key === 'payment_term_kind') return '';
    const values = spec.allowed_values ?? [];
    if (spec.label) {
      const entries=values.map(v=>[JSON.stringify(v),spec.labels?.[v] ?? optionNames[v] ?? v]);
      return resolvedChoice('axis:'+key,spec.label,entries,JSON.stringify(d.scenario_axes?.[key]));
    }
    if (values.length === 1) return `<div class="term-fixed"><span>${escape(axisLabels[key] ?? '产品条件')} · 已确定</span><strong>${escape(optionNames[values[0]] ?? values[0])}</strong><input type="hidden" name="axis:${escape(key)}" value="${escape(JSON.stringify(values[0]))}"></div>`;
    return choice(`axis:${key}`,axisLabels[key] ?? '产品条件', [['','请选择'],...values.map(v => [JSON.stringify(v),optionNames[v] ?? v])],
      d.scenario_axes?.[key] === undefined ? '' : JSON.stringify(d.scenario_axes[key]),spec.required);
  }).join('');
  // Output tables and missing cash-value inputs are separate. A completed trial
  // can carry output keys even when no manual table selection is accepted.
  const keys = Array.isArray(state.trial?.table_keys) ? state.trial.table_keys : [];
  const tableChoices = [...new Set(keys.filter(key => typeof key === 'string' && key.trim()))];
  const needsTable = tableChoices.length > 1 &&
    (state.trial?.missing ?? []).some(key => key === 'table_key' || key === '适用现价表');
  return `<form id="trial-form" class="trial-form"><fieldset class="trial-group"><legend>投保与交易条件</legend><div class="fields">
    ${numbers('age','投保年龄',d.age,{required:true})}
    ${choice('sex','性别',[['','请选择'],['female','女'],['male','男']],d.sex,true)}
    <div id="payment-field">${paymentControl(d,periods)}</div>
    <div id="amount-field">${amountControl(d)}</div>
    ${numbers('amount','金额（元）',d.amount,{required:true,angle:'money'})}
    <div id="term-field">${termControl(d)}</div>
    ${state.product.id === 217 || d.care_max_years != null ? numbers('care_max_years','最长护理期（年）',d.care_max_years) : ''}
    ${axes}${needsTable ? choice('table_key','适用现价表',[['','请选择'],...tableChoices.map((key) => [key,key])],d.table_key) : ''}
    </div></fieldset><div id="dividend-fields">${dividendControls(d)}</div>
    ${state.options.relationship?.main ? `<div class="pair-choice"><label><input type="checkbox" name="pair_enabled" ${d.pair_enabled ? 'checked' : ''}>与${state.product.id === 114 ? '附险 #115' : '主险 #114'}联合演示</label>
    ${d.pair_enabled ? numbers('partner_basic_amount',state.product.id === 114 ? '附险基本保额（元）' : '主险基本保额（元）',d.partner_basic_amount,{required:true,angle:'money'}) : ''}
    <small>${state.product.id === 115 ? '建议主险基本保额 100,000 元，可修改。' : ''}共享投保年龄、性别、期交年数与保障期限。${pdfLink(state.options.relationship.evidence_document,state.options.relationship.page,'附险条款 ↗')}</small></div>` :
    state.options.relationship ? `<div class="pair-choice"><p>主险为 ${escape(state.options.relationship.main_name)}。${state.product.id === 217 ? '本表按说明书原情景单列演示：长期护理金和生命尊严金为不同触发情景，不可相加。' : escape(state.options.relationship.reason)}</p>${pdfLink(state.options.relationship.evidence_document,state.options.relationship.page,'查看说明书组合依据 ↗')}</div>` : ''}
    <div class="trial-actions"><button type="submit" class="primary" ${state.busy || !periods.length ? 'disabled' : ''}>${state.busy ? '正在计算…' : '试算并出表'}</button>
    <button type="button" data-reset-draft>用存档条件填表</button><span role="status" id="trial-message"></span></div></form>`;
}

function captureTrialForm(form) {
  const fields = new FormData(form);
  // Reference selection is internal. Preserve the last matched case across amount edits.
  const draft = {scenario_axes:{},dividend_scenario_id:state.draft?.dividend_scenario_id,
    dividend_factor:state.draft?.dividend_factor ?? 100,partner_basic_amount:state.draft?.partner_basic_amount ?? ''};
  for (const [key,value] of fields) {
    if (key === 'payment_period' || key === 'custom_rate') continue;
    if (key === 'accumulation_rate' && value === 'custom') {
      draft.customRate = true;
      const rate = fields.get('custom_rate');
      if (rate != null && rate !== '') draft.accumulation_rate = Number(rate);
      continue;
    }
    if (key.startsWith('axis:')) {
      if (value !== '') draft.scenario_axes[key.slice(5)] = JSON.parse(value);
    } else if (['age','coverage_years','care_max_years','dividend_factor','accumulation_rate'].includes(key)) {
      if (value !== '') draft[key] = Number(value);
    } else {
      draft[key] = value;
    }
  }
  applyPayment(draft,fields.get('payment_period'));
  applyDividend(draft);
  return draft;
}

function trialNotice(trial) {
  if (!trial) return '';
  const issue = trial.issue;
  const issueCode = typeof issue === 'string' ? issue : issue?.code ?? issue?.reason;
  const hasMissing = trial.status === 'needs_conditions' || trial.missing?.length || trial.case.tables.some(t => t.missing);
  if (!hasMissing && !issueCode && trial.case.tables.length) return '';
  const reason = issues[issueCode] ?? (issueCode ? '当前条件缺少可执行的费率、现价或给付依据，请核对投保条件和对应原件。' : null) ?? (trial.case.curve ? null : reasons[trial.case.scenario_reason] ?? chineseReason(trial.case.scenario_note,null));
  if (trial.status !== 'needs_conditions' && !trial.missing?.length && !reason && !trial.case.tables.some(t => t.missing) && trial.case.tables.length) return '';
  return `<div class="trial-notice" role="status"><strong>${trial.case.tables.length ? '已生成试算表，部分项目仍有缺项' : '当前条件未生成年度演示'}</strong>
    ${trial.missing?.length ? `<p>缺少或需核对 ${escape(trial.missing.map((key) => axisLabels[key] ?? ({age:'投保年龄',sex:'性别',payment_years:'交费期间',coverage_years:'保障期间',annual_premium:'年交保费',basic_amount:'基本保额',premium_rate:'费率',cash_value:'现金价值'})[key] ?? chineseReason(key,'所需条件')).join('、'))}。</p>` : ''}
    ${reason ? `<p>${escape(reason)}</p>` : ''}<p><a href="#originals">对照费率表、现价表及说明书 ↓</a></p></div>`;
}

async function submitTrial(form) {
  state.draft = captureTrialForm(form);
  const {amountField,amount,pair_enabled,customRate,...fields} = state.draft;
  if (!pair_enabled) delete fields.partner_basic_amount;
  if (!state.options.curve) delete fields.dividend_factor;
  if (!fields.payment_mode) {
    query('#trial-message').textContent = '请选择当前条件下可用的交费期间。';
    return;
  }
  if (!hasRateInput(fields.dividend_option)) delete fields.accumulation_rate;
  if (fields.payment_mode === 'single') delete fields.payment_years;
  const conditions = Object.fromEntries(Object.entries({...fields,[amountField]:amount}).filter(([,v]) => v !== ''));
  const selected = state.product.id;
  const request = state.request;
  const started = Date.now();
  state.busy = true;
  state.trial = null;
  query('#illustration-result')?.remove();
  query('.summary')?.remove();
  query('.trial-notice')?.remove();
  [...form.elements].forEach((el) => { el.disabled = true; });
  const waiting = query('#trial-message');
  waiting.textContent = '正在按本次条件试算…';
  const clock = setInterval(()=>{
    if (request === state.request && state.busy) waiting.textContent = '正在计算年度利益 · 已等候 '+Math.floor((Date.now()-started)/1000)+' 秒';
  },1000);
  try {
    const response = await fetchPage(`/api/trial/${selected}`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(conditions)});
    const result = await response.json();
    if (request !== state.request || state.product.id !== selected || state.mode !== 'live') return;
    if (!response.ok) throw new Error(result.message);
    if (result.case?.curve?.referenceId) state.draft.dividend_scenario_id=result.case.curve.referenceId;
    Object.assign(state,{trial:result,submitted:conditions,term:result.term,tableIndex:0,onlyMissing:false,busy:false,trialDirty:false});
    renderProduct();
    (query('#illustration-result') ?? query('.trial-notice'))?.scrollIntoView({block:'nearest'});
  } catch (error) {
    if (request === state.request && state.product.id === selected && state.mode === 'live') {
      query('#trial-message').textContent = chineseReason(error.message,'试算暂不可用，请核对条件和对应原件。');
      [...form.elements].forEach((el) => { el.disabled = false; });
    }
  } finally {
    clearInterval(clock);
    if (request === state.request) state.busy = false;
  }
}

function displayNumber(amount,column) {
  if (column.display_decimals && Number(amount)!==0)
    return Number(amount).toLocaleString('en-US',{minimumFractionDigits:column.display_decimals,maximumFractionDigits:column.display_decimals});
  return formatNumber(amount);
}

function renderTable() {
  const [, table] = active();
  const hasYearColumn = /^保单年度末?(?:[／/（(]|$)/.test(table.columns[0].label.replace(/\s/g,''));
  const year = query('#year-select')?.value;
  const rows = table.rows.map((row, rowIndex) => ({row,rowIndex})).filter(({row}) => (!year || String(row.year)===year) && (!state.onlyMissing || row.cells.some(c => c.gap)));
  query('#table-target').innerHTML = rows.length ? `<div class="scroll-table" tabindex="0" aria-label="逐年演示表">
    <table aria-label="${escape(tableName(table,state.tableIndex))}"><thead>${headerRows(table.columns,hasYearColumn)}</thead><tbody>${rows.map(({row,rowIndex}) => `<tr>${hasYearColumn ? '' : `<th scope="row" class="year">${escape(row.year)}</th>`}
    ${row.cells.map((c,i) => {
      const amount = c.amount != null ? displayNumber(c.amount,table.columns[i]) : c.value ?? (c.status === 'not_applicable' ? '不适用' : '—');
      const label = c.status==='original' ? amount+'（披露）' : c.approximation ? formatNumber(c.approximation.amount,true) : c.gap ? '缺项' : amount;
      const klass = c.gap ? 'gap' : c.status === 'not_applicable' ? 'na' : '';
      const details = `<button class="cell ${klass}" data-row="${rowIndex}" data-column="${i}" aria-label="第${escape(row.year)}年 ${escape(table.columns[i].label)} ${escape(label)}">${escape(label)}</button>`;
      return i === 0 && hasYearColumn ? `<th scope="row" class="year actual">${details}</th>` : `<td>${details}</td>`;
    }).join('')}</tr>`).join('')}</tbody></table></div>` : '<p class="note-inline">当前表没有缺项年度。</p>';
}

function caseScope(caseData,table) {
  const grouped = new Map();
  for (const reason of Object.values(caseData.calculation_gaps ?? {})) grouped.set(reason,(grouped.get(reason) ?? 0)+1);
  let openRounding = false;
  for (const row of table.rows) for (const [index,cell] of row.cells.entries()) {
    if (cell.gap) {
      if (['display_rounding_rule_unverified','display_amount_differs_from_original'].includes(cell.reason)) openRounding = true;
      const reason = chineseReason(cell.reason);
      grouped.set(reason,(grouped.get(reason) ?? 0)+1);
    }
  }
  const pending = (table.paired || caseData.curve || (state.mode === 'archive' && state.product.refreshed) ? [] : caseData.pending ?? []).filter((item) => openRounding ||
    !['display_rounding_rule_unverified','source_integer_rounding_mode_unverified'].includes(item.reason))
    .map((item) => chineseReason(item.reason, chineseReason(item.detail, '该场景的部分执行依据尚待核定。')));
  if (!pending.length && !grouped.size) return '';
  const issues = [...new Set(pending)].map(s => `<li>${escape(s)}</li>`);
  for (const [reason,count] of grouped) issues.push(`<li>${escape(reason)} <strong>${count} 格</strong></li>`);
  return `<section class="case-extras"><h3>缺项依据</h3><ul>${issues.join('')}</ul></section>`;
}

function renderProduct() {
  const p = state.product;
  const [caseData, table] = active();
  const docCards = allDocuments().map((d) => `<${d.available ? 'a' : 'span'} class="file" ${d.available ? `href="/originals/${d.id}.pdf" target="_blank" rel="noopener"` : ''}>
    <strong>${escape(documentTypes[d.type] ?? '其他原件')} ${d.available ? '↗' : ' · 未归档'}</strong><small>原件 #${d.id}</small></${d.available ? 'a' : 'span'}>`).join('');
  const caseInfo = Object.entries(caseData?.conditions?.scenario_axes ?? {}).filter(([k])=>k!=='plan').map(([key,val]) =>
    `${axisLabels[key] ?? ({age:'投保年龄',sex:'性别',payment_years:'交费期间',coverage_years:'保障期间',annual_premium:'年交保费',basic_amount:'基本保额',premium_rate:'费率',cash_value:'现金价值'})[key] ?? chineseReason(key,'所需条件')} ${optionNames[val] ?? val}`).join(' · ');
  const live = state.mode === 'live';
  const tableStatus = Object.keys(caseData?.calculation_gaps ?? {}).length ? '包含原案披露值' : table?.missing ? '存在缺项' : '已出表';
  query('#workspace').innerHTML = `<section class="hero">
    <p class="company">#${p.id} · ${escape(p.company)}${p.delivery ? ' · '+escape(p.delivery.label)+' · '+escape(p.delivery.version) : ''}</p><h1>${escape(p.name)}</h1>
    <div class="chips"><span class="chip ${table ? (table.missing ? 'partial' : 'full') : ''}">${live ? '自填条件试算' : '演示存档'}</span>
    ${p.candidate ? '<span class="chip partial">未独立验收 · 未发布</span>' : ''}
    <span class="chip" data-result-chip>${live ? (state.trialDirty ? '条件已修改' : state.trial ? '已出表' : '填写后出表') : p.candidate ? '待独立验收' : p.refreshed ? '存档已更新' : '存档状态以本表为准'}</span>${caseData?.review_preview ? '<span class="chip">正常身故公式 · 本地预览</span>' : ''}<a class="chip" href="#originals">查看对应 PDF ↓</a></div>
    ${!live && !p.refreshed && p.note ? `<p class="note">${escape(p.note)}</p>` : ''}</section>
    ${p.delivery?.state === 'published' ? '<div id="ask-product"></div>' : ''}
    <div id="product-tools"></div>
    <div class="modes" aria-label="演示方式"><button data-mode="live" aria-pressed="${live}">自填条件试算</button><button data-mode="archive" aria-pressed="${!live}">演示存档</button></div>
    ${live ? `<section class="panel trial"><div class="panel-head"><h2>投保条件</h2>${state.options ? `<span class="product-status">按本次提交条件生成</span>` : ''}</div>${trialForm()}</section>${!state.trialDirty ? trialNotice(state.trial) : ''}` : ''}
    ${table ? `
    <div class="summary"><div class="metric"><b>${table.rows.length}</b><span>本表年度数</span></div>
    <div class="metric ${table.missing ? 'warning' : ''}"><b>${table.missing}</b><span>本表缺项格</span></div>
    <div class="metric"><b>${escape(statusNames[caseData.guarantee_status] ?? '待核')}</b><span>本场景保证利益</span></div></div>
    <section class="panel" id="illustration-result"><div class="panel-head"><h2 id="result-heading">${live ? (state.trialDirty ? '上次试算演示表' : '本次试算演示表') : '存档演示表'}</h2>${live ? '' : `<div class="controls">
    <label>场景 <select id="scenario">${p.scenarios.map((s,i) => `<option value="${i}" ${i === state.caseIndex ? 'selected' : ''}>${i + 1}. ${escape(conditionLabel(s))}</option>`).join('')}</select></label><button type="button" data-reset-draft>用存档条件填表</button></div>`}</div>
    <p id="result-state" class="result-state" ${state.trialDirty && live ? '' : 'hidden'}>条件已修改，请重新试算出表。下表仍对应上次提交的条件。</p>
    <div class="conditions">${escape(conditionLabel(caseData))}${caseInfo ? ' · '+escape(caseInfo) : ''} · 当前表${escape(tableStatus)}</div>
    ${caseData.tables.length > 1 ? `<div class="tables" aria-label="选择演示表">${caseData.tables.map((t,i) => `<button data-table="${i}" aria-pressed="${i === state.tableIndex}">${escape(tableName(t,i))}</button>`).join('')}</div>` : ''}
    <div class="legend"><span>金额单位：元（全表统一）</span><span><i class="dot missing"></i>缺项，点击看原因</span><label><input id="gaps" type="checkbox" ${state.onlyMissing ? 'checked' : ''}>只看含缺项年度</label></div>
    <div class="year-select"><label>查看保单年度
      <select id="year-select"><option value="">全部年度</option>${table.rows.map(r=>`<option value="${escape(r.year)}">第 ${escape(r.year)} 年</option>`).join('')}</select>
    </label><span>${caseData.publication_status==='estimated' || caseData.curve?.estimatedCells ? '含情景估算 · 非保证利益可能为零' : caseData.publication_status==='unverified' ? '开发候选 · 未独立验收' : '按当前表的适用条件展示'}</span></div>
    <div id="table-target"></div>
    ${caseScope(caseData,table)}</section>` : ''}
    <section class="panel" id="originals"><div class="panel-head"><h2>对应原件</h2><span class="product-status">点金额或缺项查看对应原件页</span></div><div class="files">${docCards}</div></section>`;
  if (table) {
    renderTable();
    query('#year-select').onchange = renderTable;
  }
  if (p.delivery) document.defaultView?.productTools?.(query('#product-tools'),p,fetchPage);
  if (p.delivery?.state === 'published') {
    document.defaultView?.reviewChat?.(query('#ask-product'),p,edition,() => {
      const [current] = active();
      return {inputs: state.mode === 'live' ? (state.trialDirty || state.busy ? null : state.submitted) : current?.trialInputs,
              label: current ? conditionLabel(current) : ''};
    });
  }
}

function chineseReason(value, fallback = '该项目缺少适用的数值或执行依据，请对照原件。') {
  if (!value) return fallback;
  if (reasons[value]) return reasons[value];
  return /[\u3400-\u9fff]/.test(value) ? String(value) : fallback;
}

function showDetail(rowIndex, columnIndex) {
  const [caseData, table] = active();
  const row = table?.rows[rowIndex];
  const column = table?.columns[columnIndex];
  const cell = row?.cells[columnIndex];
  if (!cell || !column) return;
  const label = cell.approximation?.amount ?? cell.amount ?? cell.value;
  const reason = cell.gap ? chineseReason(cell.reason ?? cell.calculation?.reason) : null;
  const refs = [...new Set([...(cell.evidence_refs ?? []),...(column.evidence_refs ?? [])])]
    .map(key => caseData.evidence?.[key]).filter(Boolean);
  const rule = cell.formulaRef ? caseData.evidence?.[cell.formulaRef] : null;
  const page = rule?.page ?? cell.original?.location?.page ?? cell.estimate?.pages?.[0] ?? refs.find(e => e.page)?.page ?? caseData.scenario_page;
  const native = cell.original_cell;
  const link = native?.document_id ? pdfLink(native.document_id,native.page,'查看直接数值依据 ↗')
    : originalLink(caseData,rule?.source_ref ?? cell.original?.source_ref ?? cell.source_ref ?? table.source_ref,page,page ? `${({terms:'条款',cash:'现价表',rate:'费率表'})[rule?.source_ref] ?? '说明书'}第 ${page} 页 ↗` : '查看对应原件 ↗');
  const common = column.category === 'axis' || /(?:保单年|年龄|保[险]?费)/.test(column.label);
  // A formula is direct evidence. Otherwise link once to the relevant original page;
  // broad clause and footnote lists belong to the table notes rather than each cell.
  query('#detail-body').innerHTML = `<h2 id="detail-title">第 ${escape(row.year)} 年 · ${escape(headerPath(column).join(' · '))}</h2>
    <p class="detail-line">${cell.gap ? '<strong>缺项</strong>' : label != null ? escape(cell.amount != null || cell.approximation ? displayNumber(label,column) : label) : '—'}</p>
    ${reason ? `<p class="detail-line"><strong>缺项原因</strong>　${escape(reason)}</p>` : ''}
    ${cell.formula && !common ? `<p class="detail-line formula"><strong>本年算法</strong>　${escape(cell.formula)}</p>` : ''}
    <div class="evidence"><h3>对应依据</h3>${rule?.quote ? `<p>${escape(rule.quote)}</p>` : ''}<p>${link || '<a href="#originals" data-close-detail>查看产品原件 ↓</a>'}</p></div>`;
  query('#detail').showModal();
}

async function openProduct(id, move = false) {
  rememberDraft();
  if (state.product) state.sessions.set(state.product.id,{refreshed:state.product.refreshed,draft:state.draft,trial:state.trial,submitted:state.submitted,trialDirty:state.trialDirty,options:state.options,term:state.term,caseIndex:state.caseIndex});
  clearTimeout(state.termTimer);
  ++state.termRequest;
  const mode = state.mode;
  const request = ++state.request;
  state.product = null;
  renderCatalog();
  state.busy = false;
  query('#workspace').textContent = '正在打开产品…';
  query('#detail')?.close?.();
  if (move) history.replaceState(null,'',`?product=${id}&mode=${mode}`);
  query('#workspace').setAttribute('aria-busy','true');
  try {
    const product = await load(`/data/${id}.json`);
    if (request !== state.request) return;
    if (product.id !== id) throw new Error('产品编号不一致，请刷新目录。');
    product.delivery = state.catalog.find(row => row.id === id)?.delivery;
    const saved = state.sessions.get(id);
    const reusable = saved && saved.refreshed === product.refreshed && saved.caseIndex < product.scenarios.length &&
      Array.isArray(saved.options?.paymentChoices);
    Object.assign(state,{product,caseIndex:0,tableIndex:0,onlyMissing:false,mode,trial:null,submitted:null,draft:null,options:null,optionsError:null,busy:false,term:null,trialDirty:false,...(reusable ? saved : {})});
    history.replaceState(null,'',`?product=${id}&mode=${mode}`);
    renderCatalog();
    renderProduct();
    if (mode === 'live') await showMode('live');
    if (move && globalThis.matchMedia?.('(max-width:760px)').matches) query('#workspace').scrollIntoView();
    else query('#workspace').scrollTop = 0;
  } catch (error) {
    if (request === state.request) query('#workspace').innerHTML = `<p class="loading">打开演示归档失败 · ${escape(error.message)}</p>`;
  } finally {
    if (request === state.request) query('#workspace').setAttribute('aria-busy','false');
  }
}

async function showMode(mode,restore=false) {
  if (state.busy) return;
  rememberDraft();
  if (restore) {
    Object.assign(state,{draft:null,trial:null,trialDirty:false,term:null});
    if (state.options) state.draft = draftFromArchive(true);
  }
  state.mode = mode;
  history.replaceState(null,'',`?product=${state.product.id}&mode=${mode}`);
  state.tableIndex = 0;
  state.onlyMissing = false;
  if (mode !== 'live' || state.options) {
    renderProduct();
    if (mode === 'live') scheduleTerm();
    return;
  }
  state.optionsError = null;
  renderProduct();
  const selected = state.product.id;
  const request = state.request;
  try {
    const response = await fetchPage(`/api/trial/${selected}/options`);
    const result = await response.json();
    if (!response.ok) throw new Error(result.message || '无法读取实时试算选项。');
    if (state.request !== request || state.mode !== 'live') return;
    state.options = result;
    state.draft ??= draftFromArchive(restore);
  } catch (error) {
    if (state.request !== request) return;
    state.optionsError = error.message;
  }
  if (request === state.request && state.mode === 'live') { renderProduct(); scheduleTerm(); }
}

query('#search').addEventListener('input',renderCatalog);
query('#filters').addEventListener('click',(event) => {
  const filter = event.target.closest('[data-filter]');
  if (!filter) return;
  state.filter = filter.dataset.filter;
  query('#filters').querySelectorAll('button').forEach((button) => button.setAttribute('aria-pressed',String(button === filter)));
  renderCatalog();
});
query('#products').addEventListener('click',(event) => {
  const item = event.target.closest('[data-product]');
  if (item) openProduct(Number(item.dataset.product),true);
});
query('#workspace').addEventListener('click',(event) => {
  const table = event.target.closest('[data-table]');
  const cell = event.target.closest('[data-row]');
  const mode = event.target.closest('[data-mode]');
  if (mode) showMode(mode.dataset.mode);
  if (event.target.closest('[data-reset-draft]')) showMode('live',true);
  if (table) { rememberDraft(); state.tableIndex = Number(table.dataset.table); renderProduct(); }
  if (cell) showDetail(Number(cell.dataset.row),Number(cell.dataset.column));
});
function refreshTrialFields(form,name) {
  markTrialChanged();
  const draft = state.draft;
  const changeTerm = ['age','sex','payment_period','care_max_years'].includes(name) || name.startsWith('axis:');
  if (changeTerm) {
    state.term = null;
    delete draft.coverage_years;
    delete draft.table_key;
    form.elements.table_key?.closest('label')?.remove();
    const periods = applyPayment(draft,paymentId(draft));
    const pay = query('#payment-field');
    // Changing only the period does not replace its own focused select.
    if (name !== 'payment_period') pay.innerHTML = paymentControl(draft,periods);
    query('#amount-field').innerHTML = amountControl(draft);
    query('#term-field').innerHTML = termControl(draft);
    form.querySelector('button.primary').disabled = !periods.length;
    applyDividend(draft,name === 'payment_period');
  }
  if (name === 'pair_enabled') {
    if (draft.pair_enabled && !draft.partner_basic_amount && state.product.id === 115) draft.partner_basic_amount = '100000';
    renderProduct();
    scheduleTerm();
    return;
  }
  if (changeTerm || name==='dividend_option' ||
      (name==='accumulation_rate' && form.elements[name]?.tagName==='SELECT')) {
    const box = query('#dividend-fields');
    const focus = box.contains(document.activeElement);
    box.innerHTML = dividendControls(draft);
    if (focus) (draft.customRate ? form.elements.custom_rate : form.elements[name])?.focus({preventScroll:true});
  }
  if (changeTerm) scheduleTerm();
}

query('#workspace').addEventListener('change',(event) => {
  if (event.target.id === 'scenario') { state.caseIndex = Number(event.target.value); state.tableIndex = 0; renderProduct(); }
  if (event.target.id === 'gaps') { state.onlyMissing = event.target.checked; renderTable(); }
  const form = event.target.form;
  if (form?.id === 'trial-form') refreshTrialFields(form,event.target.name);
});
query('#workspace').addEventListener('input',event => {
  const {form,name} = event.target;
  if (form?.id !== 'trial-form') return;
  if (name === 'age' || name === 'care_max_years') refreshTrialFields(form,name);
  else markTrialChanged();
});
query('#detail').addEventListener('click',(event) => {
  if (event.target.closest('[data-close-detail]')) query('#detail').close();
});
query('#workspace').addEventListener('submit',(event) => {
  if (event.target.id !== 'trial-form') return;
  event.preventDefault();
  if (!state.busy) submitTrial(event.target);
});

try {
  state.catalog = await load('/data/catalog.json');
  renderCatalog();
  const params = new URL(location.href).searchParams;
  const ids = params.getAll('product');
  const key = ids[0]?.trim().replace(/^#/,'').toLowerCase();
  const choices = ids.length ? state.catalog.filter(p => String(p.id) === key ||
    (p.source_id && p.source_id.toLowerCase() === key)) : state.catalog.slice(0,1);
  state.mode = params.get('mode') === 'archive' ? 'archive' : 'live';
  if (ids.length <= 1 && choices.length === 1) {
    const chatPage = location.pathname.startsWith('/insurance');
    await openProduct(choices[0].id);
    if (chatPage) query('#ask-product button')?.click();
  } else {
    query('#workspace').innerHTML = '<section class="panel" role="alert"><h1>未找到指定产品</h1><p>本入口未提供该产品，或编号无效。请核对编号，或从产品目录重新选择。</p><p id="requested-id"></p></section>';
    query('#requested-id').textContent = '请求编号：' + (ids.join('、') || '未填写');
    query('#workspace').setAttribute('aria-busy','false');
  }

} catch (error) {
  query('#workspace').innerHTML = `<p class="loading">产品目录读取失败 · ${escape(error.message)}</p>`;
  query('#workspace').setAttribute('aria-busy','false');
}
