const data = JSON.parse(document.getElementById('snapshot').textContent);
const hosted = document.body.classList.contains('hosted');
document.getElementById('snapshot').remove();
const model = createFlow(data);
const app = document.getElementById('app');
const dialog = document.getElementById('panel');
const statusText = document.getElementById('live');
const state = {
  view: 'overview', metric: 'recommended', replay: !hosted && model.replayable ? ({'#replay':15000,'#1000':1000,'#15000':15000}[location.hash] || 0) : 0,
  date:'', type:'',
  provider: '', question: '', scope: null, search: '', page: 0, selected: null
};
const metrics = {recommended:'Recommendations', first:'First picks', mentioned:'Mentions', cited:'Citations'};
const labels = {
  chatgpt_search: ['ChatGPT Search', 'ChatGPT', 0],
  google_ai_overviews: ['Google AI Overviews', 'Google AI', 2],
  grok: ['Grok', 'Grok', 1]
};
const intent = {open_search:'Open search', ranking:'Ranking', comparison:'Comparison',
  constraint:'Requirement', single_choice:'Single choice', purchase:'Purchase',
  discover:'Discovery', compare:'Comparison', constraints:'Constraints', cost:'Cost',
  alternatives:'Alternatives', recommend:'Recommendation', other:'Question', demo_time:'Time', demo_budget:'Budget'};
const symbol = {overview:'flow', answers:'read', edits:'edit'};
const nav = {overview:'Overview', answers:'Answers', edits:'Page edits'};
const escapeChars = {'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'};
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => escapeChars[c]);
const num = n => n === null ? '—' : n.toLocaleString('en-US');
const amount = (n, term='answer') => `${num(n)} ${term}${n===1?'':'s'}`;
const percent = (n, base) => {
  if (!base || n === null) return '—';
  const rounded = Math.round(n * 100 / base);
  if (!rounded && n > 0) return '&lt;1%';
  return rounded === 100 && n < base ? '&gt;99%' : rounded + '%';
};
const providerName = key => labels[key][0];
const logo = key => service(labels[key][2]);
const pressed = value => `aria-pressed="${!!value}"`;
const announce = s => {statusText.textContent = s;};
const date = data.date && new Date(data.date+'T12:00:00Z').toLocaleDateString('en-GB',
  {day:'numeric', month:'short',year:'numeric',timeZone:'UTC'});
const domain = url => new URL(url).hostname.replace(/^www\./,'');
function external(url, text, cls='') {
  if (!url || !url.startsWith('https://')) return esc(text);
  if (hosted && data.excerpts?.[url]) {
    return `<button class="excerpt ${cls}" data-excerpt="${esc(url)}">${esc(text)} ${icon('read')}</button>`;
  }
  return `<a class="${cls}" href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(text)} ${icon('up')}</a>`;
}
const dates = [...new Set(model.saved.map(a=>a.date).filter(Boolean))].sort();
const isScoped = () => state.question || state.provider || state.date || state.type;
const actionRows = data.report.actions;
let view, graph;
document.title = data.brand + ' · Flow 2 · GeoLab';

function header() {
  const tabs = Object.entries(nav).filter(([id])=>id!=='edits' || !data.batch_count).map(([id, title]) =>
    `<button data-nav="${id}" ${state.view===id?'aria-current="page"':''}>${icon(symbol[id])}${title}${id==='edits' ? `<small>${actionRows.length}</small>` : ''}</button>`).join('');
  const brand = `${mark}GeoLab <span>Flow 2</span>`;
  const actions = data.scenario ? `<div class="scenario" role="group" aria-label="Buyer need">
    <a href="/demo" ${data.scenario==='time'?'aria-current="page"':''}>Evening</a>
    <a href="/demo?scenario=budget" ${data.scenario==='budget'?'aria-current="page"':''}>€25 budget</a>
  </div>` : `<a class="new-audit" href="/">New audit ${icon('arrow')}</a>`;
  return `<header class="mast"><div class="wrap bar">
    ${hosted ? `<a class="wordmark" href="/">${brand}</a>` : `<div class="wordmark">${brand}</div>`}
    <nav aria-label="Report">${tabs}</nav>
    ${hosted ? actions : model.replayable ? `<div class="modes" role="group" aria-label="Data sample">
      <button data-mode="saved" ${pressed(!state.replay)}>Saved ${data.batch_count?"audits":"audit"}</button>
      ${[1000,15000].map(n=>`<button data-mode="${n}" ${pressed(state.replay===n)}>${icon('replay')}${num(n)}<span> replay</span></button>`).join('')}
    </div>` : `<button class="quiet" data-about>Aggregate report ${icon('info')}</button>`}
  </div></header>`;
}

function filters() {
  const q = model.questions.find(q => q.id===state.question);
  return `<div class="filters">
    <button class="control" data-questions ${pressed(q||state.type)}>${icon('list')}${q ? 'Q'+q.number+' · '+intent[q.type] : intent[state.type] || 'All questions'}${icon('down')}</button>
    <label class="control pick ${state.provider?'chosen':''}">
      ${state.provider ? logo(state.provider) : icon('filter')}${state.provider ? labels[state.provider][1] : 'All services'}${icon('down')}
      <select aria-label="AI service" id="provider"><option value="">All services</option>
      ${model.providers.map(p=>`<option value="${p}" ${p===state.provider?'selected':''}>${providerName(p)}</option>`).join('')}</select>
    </label>
    ${dates.length>1 ? `<label class="control pick ${state.date?'chosen':''}">${esc(state.date) || 'All dates'}${icon('down')}
      <select aria-label="Audit date" id="date"><option value="">All dates</option>
      ${dates.map(d=>`<option value="${esc(d)}" ${d===state.date?'selected':''}>${esc(d)}</option>`).join('')}</select>
    </label>` : ''}
    ${isScoped() ? `<button class="reset" data-reset aria-label="Reset filters">${icon('close')}</button>` : ''}
  </div>`;
}

function intro() {
  const canFilter = (data.evidence && state.view==='overview') ||
    (state.view==='answers' && !state.scope && model.saved.length);
  const info = [data.url ? external(data.url, domain(data.url)) : esc(data.market),
    date, data.batch_count ? amount(data.batch_count,'audit') : '', data.synthetic ? 'Fictional example' : ''].filter(Boolean).join('<i></i>');
  const q = canFilter && model.questions.find(q=>q.id===state.question);
  return `<div class="intro">
    <div class="identity"><div class="meta">${info}<i></i>
      <button data-about>${data.status==='partial'||data.candidate_count>data.report.metrics.length-1?'Partial report':'Report details'} ${icon('info')}</button></div>
      <h1>${esc(data.brand)}</h1></div>
    ${canFilter ? filters() : ''}
  </div>${state.replay ? `<div class="replay">${icon('replay')}<span><b>Simulated volume</b> · ${num(state.replay)} attempts replayed from ${num(model.saved.length)} saved attempts. ${state.view==='edits'?'Edits use the original audit.':'No new responses.'}</span></div>` : ''}
  ${q ? `<div class="prompt">${esc(q.text)}</div>` : ''}`;
}

function choices() {
  return `<div class="choices" role="group" aria-label="Visibility metric">
    ${Object.entries(metrics).map(([key,title])=>`<button data-metric="${key}" ${pressed(key===state.metric)}>${title}</button>`).join('')}
  </div>`;
}

function metricHint() {
  return {
    recommended: 'One answer can recommend several brands.',
    first: 'Each answer has at most one first pick.',
    mentioned: 'Mentioning a brand does not imply a recommendation.',
    cited: 'Citations count links to known brand websites. Unknown sites are excluded.'
  }[state.metric];
}

function edgeText(edge) {
  const node = view.nodes[edge.source];
  const name = view.groups[edge.target].name;
  return `${providerName(node.provider)} → ${name} · ${num(edge.count)} of ${amount(node.total)}`;
}

function streams(series=view) {
  const interactive = series === view;
  graph = layoutFlow(series);
  const colors = [['#658bff','#1744f4'],['#ffbb83','#fa6729'],['#ffbc88','#ff7b32'],
    ['#ffbb87','#f48c43'],['#ffbd91','#f99e61'],['#b3c2d7','#8296b4']];
  const tone = i => series.groups[i].id===-1 ? 5 : i;
  const rails = (list, right) => list.map(({start,size},i)=>size ?
    `<rect x="${right?554:0}" width="6" y="${start-.75}" height="${size+1.5}" rx="2.5" fill="${right?colors[tone(i)][1]:'#243654'}"/>` : '').join('');
  const paths = graph.ribbons.map(({y,z,width,target},index) => {
    const d = `M4 ${y} C238 ${y},322 ${z},556 ${z} V${z+width} C322 ${z+width},238 ${y+width},4 ${y+width}Z`;
    if (!interactive) return `<path class="ribbon tone${tone(target)}" fill="url(#ink${tone(target)})" d="${d}"/>`;
    const label = esc(edgeText(graph.ribbons[index]));
    return `<path data-edge="${index}" class="ribbon tone${tone(target)}" role="button" tabindex="0"
      aria-label="${label}" fill="url(#ink${tone(target)})" d="${d}"><title>${label}</title></path>`;
  });
  // Put the audited brand on top where the bands cross.
  return `<svg class="streams" viewBox="0 0 560 360" preserveAspectRatio="none" ${interactive?'role="group" aria-label="Answers by service and brand"':'aria-hidden="true"'}>
    <defs>${colors.map(([a,b],i)=>`<linearGradient id="ink${i}"><stop stop-color="${a}" stop-opacity=".53"/><stop offset="1" stop-color="${b}"/></linearGradient>`).join('')}</defs>
    ${[140,280,420].map(x=>`<path stroke="#d3ddec" stroke-width="1" stroke-dasharray="2 5" d="M${x} 0v360"/>`).join('')}
    ${paths.reverse().join('')}${rails(graph.left,false)}${rails(graph.right,true)}
  </svg>`;
}

function chart() {
  const {base,nodes,groups} = view;
  const from = nodes.map(({provider,total},i)=>`<button data-node="${i}" ${total?'':'disabled'}>
    ${logo(provider)}<span><span class="long">${providerName(provider)}</span><span class="short">${labels[provider][1]}</span>
      <small>${amount(total)}</small></span></button>`).join('');
  const to = groups.map(({id,count,name,members},i)=>`<button class="${id===0?'client':id===-1?'tail':''}" data-group="${i}"
    ${count?'':'disabled'} aria-label="${esc(name)}, ${num(count)} of ${amount(base)}" title="${esc(name)}">
    <span class="name">${esc(name)}${members?`<span class="more"> (${members.length})</span>`:''}</span>
    <small>${num(count)}<span> / ${num(base)}</span></small><strong>${percent(count,base)}</strong></button>`).join('');
  const n = Math.max(groups.length, nodes.length);
  return `<div class="plot n${n}">
    <div class="providers">${from}</div>${streams()}<div class="destinations">${to}</div>
    </div>`;
}

function lead() {
  const {client,base} = view;
  const n = client.count;
  const verb = {recommended:'recommend',first:'rank',mentioned:'mention',cited:'cite'}[state.metric] + (base===1?'s':'');
  if (!base) return 'No usable answers in this selection';
  if (n===null) return 'No verified domain for this brand';
  const tail = {first:'your brand first', cited:'your site'}[state.metric] || 'your brand';
  return `<b>${num(n)} of ${num(base)}</b> ${base===1?'answer':'answers'} ${verb} ${tail}`;
}

// Totals cannot identify any service or supporting answer. Show one pooled
// source, with no synthetic "other" bucket, paths to answers or attribution.
function combinedChart() {
  const {client, ranked, base} = view;
  const groups = [client, ...ranked.slice(1).filter(b=>b.count>0).slice(0,4)];
  const edges = groups.map(({count},target)=>({source:0,target,count})).filter(e=>e.count>0);
  if (!edges.length) return ranking();
  return `<p class="combined">All services combined. Only brand totals are available.${ranked.length>groups.length?' See all brands for the full list.':''}</p>
    <div class="plot combined-plot n${groups.length}">
      <div class="providers"><button data-all>All services<small>${amount(base)}</small></button></div>
      ${streams({nodes:[{}],groups,edges})}
      <div class="destinations">${groups.map(({id,count,name})=>
        `<button disabled class="${id===0?'client':''}" title="${esc(name)}">
          <span class="name">${esc(name)}</span><small>${num(count)}<span> / ${num(base)}</span></small><strong>${percent(count,base)}</strong>
        </button>`).join('')}</div>
    </div>`;
}

function offers() {
  if (!hosted || !data.report.comparison.length) return '';
  return `<section class="sheet comparison"><h2>Competitor offers</h2>
    <p class="fine">Details from competitor websites across the full audit.</p>
    ${data.report.comparison.map(c=>`<article>
      <h3>${external(c.url,c.name)}</h3>
      <p><small>Features</small>${esc(c.features.join(' · ') || '—')}</p>
      <p><small>Price</small>${esc(c.price || '—')}</p>
      <p><small>Terms</small>${esc(c.terms || '—')}</p>
    </article>`).join('')}</section>`;
}

function overview() {
  const {base, attempts, ranked} = view;
  const count = data.evidence ? attempts.length : data.report.coverage.planned;
  const content = hosted && !data.evidence ? combinedChart() :
    !data.evidence ? `<div class="fallback">This snapshot has brand totals only. Service and question breakdowns need the original analysis evidence.</div>${ranking()}` :
    view.edges.length ? chart() :
      `<div class="empty"><h3>${base?'No matching '+metrics[state.metric].toLowerCase():'No usable answers'}</h3>
        <p>${base?metricHint():'Unavailable attempts are excluded from all rates.'}</p>
        <button class="link" data-all>Inspect attempts ${icon('arrow')}</button></div>`;
  return `<figure data-picture class="sheet overview" aria-label="${metrics[state.metric]} by brand">
    <div class="sheet-top">${choices()}
      <button data-all class="count">${num(base)} usable ${base===1?'answer':'answers'}${count!==base?' of '+amount(count,'attempt'):''} ${icon('right')}</button>
    </div>
    <div class="finding"><h2>${lead()}</h2>
      ${data.evidence && base && state.metric==='recommended' && view.client.counts.cited!==null ?
        `<button class="citations" data-metric="cited">${icon('source')}${num(view.client.counts.cited)} of ${num(base)} ${base===1?'cites':'cite'} your site ${icon('right')}</button>` : ''}
    </div>
    ${content}
    <figcaption class="foot">
      <span class="hint">${icon('info')}<span id="hint">${metricHint()}</span></span>
      ${data.evidence || hosted ? `<button class="link" data-rank>All ${amount(ranked.length,'brand')} ${icon('arrow')}</button>` : ''}
    </figcaption>
  </figure>${actionRows.length?teaser():''}${offers()}`;
}

function ranking() {
  const keys = Object.keys(metrics);
  return `<div class="ranks"><div class="rank rank-head"><span>Brand</span>${['Rec.','First','Ment.','Cited'].map((title,i)=>
    `<button data-sort="${keys[i]}" ${pressed(state.metric===keys[i])} title="${metrics[keys[i]]}">${title}</button>`).join('')}</div>
    ${view.ranked.map(({id,name,counts})=>`<div class="rank ${!id?'client':''}">
      <span>${esc(name)}</span>${keys.map(k=>{
        const count=counts[k];
        const value = count===null ? '—' : num(count);
        return (count && data.evidence) ?
          `<button data-brand="${id}" data-key="${k}" aria-label="${esc(name)}, ${value} ${metrics[k].toLowerCase()}">${value}</button>` :
          `<span>${value}</span>`;
      }).join('')}</div>`).join('')}
    <p class="fine">Counts use ${amount(view.base)}. A dash means the brand website is unknown.</p></div>`;
}

function details() {
  const {coverage,metrics:brands}=data.report;
  const missing = brands.slice(1).filter(b=>b.cited===null).length;
  return `<div class="details">
    <h3>${esc(data.product)}</h3>
    <p>${amount(model.questions.length,'saved question')} · ${amount(coverage.planned,'planned attempt')} · ${amount(coverage.ok,'usable answer')}. ${amount(coverage.error,'error')} and ${amount(coverage.no_overview,'missing AI Overview')}.</p>
    <p>These synthetic buyer questions test visibility. They do not measure search demand.</p>
    ${data.batch_count ? '<p>Counts combine compatible local reports. Each original report retains its own page edits.</p>' : ''}
    <p>${num(brands.length-1)}${data.candidate_count ? ' of '+num(data.candidate_count) : ''} competitors are in the report. ${missing?num(missing)+' have no verified website. Their citation counts are unknown.':''}</p>
    ${data.evidence?`<h3>How to read the chart</h3>
      <p>Ribbon width shows how many usable answers connect a service to a brand. Each brand counts once per answer. Rates use the usable answers in your selection.</p>
      <p>The audited brand stays first. The next four are ranked by the selected metric, with ties in report order. The “Other brands” row combines the remaining matches and counts each answer once.</p>` :
      `<p>This snapshot includes ${amount(model.saved.length,'attempt')}. Brand totals describe the full report. Service and question breakdowns require complete answer evidence.</p>`}
    <p>A mention can be neutral. A first pick is the first recommended option. A citation requires a link to the brand’s domain. The saved analysis may count alternate brand names.</p>
    ${!hosted && model.replayable?`<h3>Replay at 1,000 or 15,000</h3><p>This display test cycles through the same ${amount(model.saved.length,'attempt')} in question order, stopping at the chosen count. It measures no new opinions. Each v1 audit supports up to 120 attempts. This local view can combine compatible saved audits.</p>`:''}
    <p class="fine">${hosted?'':'Local copy · '}${data.synthetic?'Fictional example':'Saved analysis'} · ${data.excerpts?'Source links open fictional excerpts.':'Source links open externally.'}</p>
  </div>`;
}


let qPage = 0;
const questionSize = 20;
function questionList() {
  const types = [...new Set(model.questions.map(q=>q.type))];
  return `<div class="chooser">
    <p class="fine">Synthetic buyer questions for this visibility test. They do not measure search demand.</p>
    <label class="search">${icon('search')}<input type="search" aria-label="Find a question" id="qsearch" placeholder="Find a question"></label>
    <div class="type-list"><button data-question="" ${pressed(!state.question&&!state.type)}>All questions</button>${types.map(t=>
      `<button data-type="${t}" ${pressed(t===state.type)}>${intent[t]}</button>`).join('')}</div>
    </div><div id="options" class="q-list">${options('')}</div>`;
}
function options(value) {
  const q = value.toLowerCase().trim();
  const found = model.questions.filter(r=>!q || r.text.toLowerCase().includes(q) || 'q'+r.number===q);
  const items = found.slice(qPage*questionSize, (qPage+1)*questionSize);
  return `${found.length>questionSize?`<div class="paging">${amount(found.length,'question')}<div>
    <button data-qpage="-1" aria-label="Previous questions" ${qPage?'':'disabled'}>${icon('left')}</button>
    <button data-qpage="1" aria-label="Next questions" ${(qPage+1)*questionSize>=found.length?'disabled':''}>${icon('right')}</button></div></div>`:''}
    ${items.map(r=>`<button data-question="${esc(r.id)}" ${pressed(state.question===r.id)}>
    <small>Q${r.number} · ${intent[r.type]}</small><span>${esc(r.text)}</span>${state.question===r.id?icon('check'):''}</button>`).join('') || '<p class="empty">No matching questions</p>'}`;
}

function teaser() {
  const action = actionRows[0];
  const title = state.replay || isScoped() ? 'Full audit edit' : 'Suggested edit';
  const sentence = action.action.match(/^.*?[.!?](?=\s|$)/)?.[0] || action.action;
  return `<section class="teaser"><h3>${icon('edit')}${title}</h3>
    <p>${esc(sentence)}</p><button class="control" data-nav="edits">Review edits ${icon('arrow')}</button></section>`;
}

function edits() {
  const empty = hosted
    ? `<div class="empty"><p>The answers and source pages didn’t support a specific edit.</p>
        <button class="control" data-nav="answers">Review answers ${icon('arrow')}</button></div>`
    : '<p class="empty">Only edits with complete supporting evidence appear here.</p>';
  return `<section class="sheet edits">
    <div class="sheet-top"><h2>Page edits</h2><span class="fine">Full saved audit · ${amount(data.report.coverage.ok,'usable answer')}</span></div>
    ${actionRows.map((a,i)=>`<article class="edit"><div class="number">${String(i+1).padStart(2,'0')}</div>
      <div><h3>${esc(a.action)}</h3><p>${esc(a.observation)}</p>
      ${a.target_url?external(a.target_url, domain(a.target_url),'target'):''}</div>
      <button class="control" data-action="${i}">${amount(a.answer_ids.length)} ${icon('arrow')}</button>
      </article>`).join('') || empty}
  </section>`;
}

const pageSize = 10;
const reason = row => row.status==='error' ? 'Service error' : 'No AI Overview';
// Keep one searchable copy per original answer, including in replay mode.
const searchText = new Map();
function matchesText(row, query) {
  if (!searchText.has(row.id)) {
    searchText.set(row.id, [providerName(row.provider), row.question.text, row.text || reason(row)].join('\n').toLowerCase());
  }
  return searchText.get(row.id).includes(query);
}
function resultRows() {
  const scope = state.scope;
  const query = state.search.toLowerCase().trim();
  const candidates = scope ? scope.rows : view.attempts;
  if (!query) return candidates;
  if (/^#\d+$/.test(query)) return candidates.filter(r=>r.serial===Number(query.slice(1)));
  return candidates.filter(r => r.id.toLowerCase()===query || matchesText(r,query));
}

function readAnswer(row) {
  if (!row) return `<div class="empty"><h3>No matching answers</h3><p>Try a different search or clear the filters.</p></div>`;
  const sources = row.sources;
  const evidence = data.evidence?.[data.brand];
  const status = evidence && row.status==='ok' ?
    (evidence.first.includes(row.id)?'First pick':evidence.recommended.includes(row.id)?'Recommended':
      evidence.mentioned.includes(row.id)?'Mentioned':'No mention') : '';
  return `<article class="reader" tabindex="-1">
    <div class="byline">${logo(row.provider)}${providerName(row.provider)}<small>${state.replay?'Replay #'+num(row.serial)+' · ':''}${row.date?esc(row.date)+' · ':''}${esc(row.id)} · Run ${row.repeat}</small></div>
    <h3>${esc(row.question.text)}</h3>
    ${row.status==='ok'?`
      <div class="attribution">${status?`<span>Your brand · <b>${status}</b></span>`:''}
        <a href="#sources">${icon('source')}${amount(sources.length,'source')} ${icon('down')}</a></div>
      <div class="raw">${esc(row.text)}</div>
      <h4 id="sources">Sources · ${num(sources.length)}</h4>
      ${sources.map(s=>external(s.url,s.title || domain(s.url),'source')).join('') || '<p>No source links in this answer.</p>'}` :
      `<p>${reason(row)}. This attempt is excluded from all rates.</p>`}
  </article>`;
}

function results() {
  const matches = resultRows();
  const pages = Math.ceil(matches.length/pageSize);
  const start = state.page*pageSize;
  const rows = matches.slice(start,start+pageSize);
  const current = rows.find(a=>a.serial===state.selected) || rows[0];
  const item = row => `<button data-row="${row.serial}" ${pressed(row===current)}>
    ${logo(row.provider)}<span><b>${esc(row.question.text)}</b><small>${labels[row.provider][1]} · ${row.status!=='ok'?reason(row):state.replay?'#'+num(row.serial):esc(row.id)+' · Run '+row.repeat}</small></span>${icon('right')}</button>`;
  return `<div class="ledger"><div class="paging"><span>${matches.length?num(start+1)+'–'+num(start+rows.length):0} of ${num(matches.length)}</span>
    <div><button data-page="start" aria-label="First page" ${!start?'disabled':''}>First</button><button data-page="-1" aria-label="Previous page" ${!start?'disabled':''}>${icon('left')}</button>
    <button data-page="1" aria-label="Next page" ${state.page+1>=pages?'disabled':''}>${icon('right')}</button><button data-page="end" aria-label="Last page" ${state.page+1>=pages?'disabled':''}>Last</button></div></div>
    <div class="items">${rows.map(item).join('')}</div></div>${readAnswer(current)}`;
}

function answers() {
  const s = state.scope;
  return `<section class="sheet inspector">
    <div class="sheet-top"><div class="scope">
      ${s ? `<button class="link" data-back>${icon('left')}${s.action?'Page edits':'Overview'}</button>`:''}
      <h2>${esc(s?.title || 'All attempts')}</h2>
      ${s?`<button data-all class="clear" aria-label="Clear answer selection">${icon('close')}</button>`:''}
    </div>
    <label class="search">${icon('search')}<input id="search" type="search" aria-label="Search answers" placeholder="Search text, ID or #number" value="${esc(state.search)}"></label></div>
    ${s?.note?`<div class="context">${esc(s.note)}</div>`:''}
    <div id="results">${results()}</div>
  </section>`;
}

function openDialog(title, body) {
  dialog.innerHTML = `<div class="dialog-top"><h2 id="dialog-title">${title}</h2>
    <button data-close aria-label="Close">${icon('close')}</button></div>${body}`;
  if (!dialog.open) dialog.showModal();
  dialog.querySelector('[data-close]').focus({preventScroll:true});
  dialog.scrollTop = 0;
}

function render(focus) {
  view = model.measure(state);
  app.innerHTML = header()+`<main class="wrap">${intro()}${({overview,edits,answers})[state.view]()}</main>`;
  if (focus) app.querySelector(focus)?.focus({preventScroll:true});
  announce(nav[state.view]+' · '+num(view.base)+' usable answers');
}
function resetResults() {
  Object.assign(state,{page:0, selected:null, search:'', scope:null});
}
function navigate(id, scope=null) {
  resetResults();
  state.scope = scope;
  state.view = id;
  render(`[data-nav="${id}"]`);
  window.scrollTo(0,0);
}
function showAnswers(title, rows, note='', action=false) {
  navigate('answers',{title,rows,note,action});
  announce(title+' · '+amount(rows.length));
}
function inspect(group, provider='', key=state.metric) {
  const filter = view.attempts.filter(a => a.status==='ok' && group.ids.has(a.id) &&
    (!provider || provider===a.provider));
  const title = [provider && providerName(provider), group.name].filter(Boolean).join(' → ');
  const q = model.questions.find(q=>q.id===state.question);
  const note = [metrics[key], amount(filter.length), !provider && state.provider && providerName(state.provider),
    state.date, intent[state.type], q?.text, group.members && 'Includes '+group.members.map(b=>b.name).join(', ')].filter(Boolean).join(' · ');
  showAnswers(title,filter,note);
}

function pageResults(focus) {
  document.getElementById('results').innerHTML = results();
  if (focus) app.querySelector(focus)?.focus({preventScroll:true});
  announce(app.querySelector('.paging span').textContent+' attempts');
}
function highlight(target) {
  const plot = app.querySelector('.plot');
  if (!plot || !data.evidence) return;
  const control = target?.closest?.('[data-edge],[data-group],[data-node]');
  const d = control?.dataset || {};
  const link = graph.ribbons[d.edge];
  const source = link?.source ?? Number(d.node);
  const dest = link?.target ?? Number(d.group);
  plot.classList.toggle('highlight',!!control);
  plot.querySelectorAll('.ribbon').forEach(p=>{
    const row = graph.ribbons[p.dataset.edge];
    p.classList.toggle('lit',!!control && (isNaN(source)||row.source===source) &&
      (isNaN(dest)||row.target===dest));
  });
  document.getElementById('hint').textContent = link ? edgeText(link) : metricHint();
}

for (const type of ['pointerover','focusin']) {
  app.addEventListener(type, ev=>highlight(ev.target));
}
app.addEventListener('pointerleave',()=>highlight(null));
document.addEventListener('keydown', ev=>{
  if (ev.target.matches('[data-edge]') && (ev.key==='Enter'||ev.key===' ')) {
    ev.preventDefault();
    ev.target.dispatchEvent(new MouseEvent('click',{bubbles:true}));
  }
});
document.addEventListener('input',ev=>{
  if (ev.target.id==='qsearch') {
    qPage=0;
    document.getElementById('options').innerHTML=options(ev.target.value);
    return;
  }
  if (ev.target.id!=='search') return;
  state.search=ev.target.value;
  state.page=0;
  state.selected=null;
  pageResults();
});
document.addEventListener('change',ev=>{
  if (!['provider','date'].includes(ev.target.id)) return;
  state[ev.target.id]=ev.target.value;
  resetResults();
  render('#'+ev.target.id);
});
document.addEventListener('click',ev=>{
  if (ev.target===dialog) {
    const b=dialog.getBoundingClientRect();
    if (ev.clientX<b.left || ev.clientX>b.right || ev.clientY<b.top || ev.clientY>b.bottom) dialog.close();
    return;
  }
  if (ev.target.closest('a[href="#sources"]')) {
    ev.preventDefault();
    document.getElementById('sources').scrollIntoView({block:'start'});
    return;
  }
  const button = ev.target.closest('button,[data-edge]');
  if (!button) return;
  const d = button.dataset;
  if ('close' in d) dialog.close();
  else if (d.excerpt && data.excerpts?.[d.excerpt]) openDialog('Fictional page excerpt',
    `<div class="details"><h3>${esc(domain(d.excerpt))}</h3><p>${esc(data.excerpts[d.excerpt])}</p></div>`);
  else if ('about' in d) openDialog('Report details',details());
  else if ('rank' in d) openDialog('All brands',ranking());
  else if ('questions' in d) {
    qPage=0;
    openDialog('Buyer questions',questionList());
  } else if ('qpage' in d) {
    qPage+=Number(d.qpage);
    document.getElementById('options').innerHTML=options(document.getElementById('qsearch').value);
    dialog.scrollTop=0;
  }
  else if ('question' in d || 'reset' in d || 'type' in d) {
    dialog.close();
    if ('reset' in d) state.provider=state.date='';
    state.type=d.type || '';
    state.question=d.question || '';
    resetResults();
    render('[data-questions]');
  } else if (d.nav) navigate(d.nav);
  else if ('mode' in d) {
    state.replay = Number(d.mode) || 0;
    history.replaceState(null,'',state.replay?'#'+state.replay:'#audit');
    resetResults();
    render(`[data-mode="${d.mode}"]`);
  } else if (d.metric || d.sort) {
    state.metric=d.metric || d.sort;
    const reopen = dialog.open;
    if (reopen) dialog.close();
    render(reopen?'[data-rank]':`[data-metric="${state.metric}"]`);
    if (reopen) {
      openDialog('All brands',ranking());
      dialog.querySelector(`[data-sort="${state.metric}"]`).focus({preventScroll:true});
    }
  } else if ('all' in d) navigate('answers');
  else if ('back' in d) navigate(state.scope.action?'edits':'overview');
  else if ('edge' in d) {
    const {source,target}=graph.ribbons[d.edge];
    inspect(view.groups[target],view.nodes[source].provider);
  } else if ('node' in d) {
    const p = view.nodes[d.node].provider;
    const q = model.questions.find(q=>q.id===state.question);
    showAnswers(providerName(p),view.attempts.filter(a=>a.provider===p && a.status==='ok'), q?.text || 'All usable answers');
  } else if ('group' in d) inspect(view.groups[d.group]);
  else if ('brand' in d) {
    dialog.close();
    const name=data.report.metrics[d.brand].brand;
    inspect({name,ids:new Set(data.evidence[name][d.key])},'',d.key);
  } else if ('action' in d) {
    const action = actionRows[d.action];
    state.replay=0;
    state.provider=state.question=state.date=state.type='';
    history.replaceState(null,'','#audit');
    showAnswers('Evidence for edit '+(Number(d.action)+1),
      model.saved.filter(a=>action.answer_ids.includes(a.id)),action.action,true);
  } else if ('page' in d) {
    state.page=d.page==='start'?0:d.page==='end'?Math.floor((resultRows().length-1)/pageSize):state.page+Number(d.page);
    state.selected=null;
    pageResults(`[data-page="${d.page}"]:not(:disabled), .items button:first-child`);
  } else if ('row' in d) {
    state.selected=Number(d.row);
    app.querySelectorAll('[data-row]').forEach(row =>
      row.setAttribute('aria-pressed',String(row===button)));
    const current=resultRows().find(a=>a.serial===state.selected);
    app.querySelector('.reader').outerHTML=readAnswer(current);
    if (window.matchMedia('(max-width:740px)').matches) {
      const reader = app.querySelector('.reader');
      reader.focus({preventScroll:true});
      reader.scrollIntoView({block:'start'});
    }
    announce(providerName(current.provider)+' · '+current.id);
  }
});
render();
