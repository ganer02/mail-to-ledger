// mail-to-ledger's pages. Plain JS, no build step. Every string that came from outside (emails, labels) goes
// into the page through textContent (the h() helper), never innerHTML.
'use strict';

// ── helpers ─────────────────────────────────────────────────────────────────────────────────────────────────────
function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'value') el.value = v;
    else if (k === 'checked') el.checked = !!v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  for (const c of kids.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    el.appendChild(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}
async function api(method, url, body) {
  const opt = {method, headers: {'X-M2L': '1'}};
  if (body instanceof FormData) opt.body = body;
  else if (body !== undefined) { opt.headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body); }
  const r = await fetch(url, opt);
  if (r.status === 401) { location.href = '/login'; throw new Error('log in'); }
  let d = null;
  try { d = await r.json(); } catch (_) {}
  if (!r.ok) throw new Error((d && d.detail) || `${r.status}`);
  return d;
}
const get = (u) => api('GET', u);
const post = (u, b) => api('POST', u, b === undefined ? {} : b);
const patch = (u, b) => api('PATCH', u, b);
function toast(msg) {
  const t = h('div', {class: 'toast'}, msg); document.body.appendChild(t); setTimeout(() => t.remove(), 3500);
}
async function act(fn, okMsg) {
  try { const r = await fn(); if (okMsg) toast(okMsg); return r; } catch (e) { toast('Error: ' + e.message); throw e; }
}
const eur = (c) => c === null || c === undefined ? '-' :
  (c / 100).toLocaleString('de-DE', {minimumFractionDigits: 2, maximumFractionDigits: 2}) + ' €';
const usd = (c) => c === null || c === undefined ? '-' : (c < 0 ? '-$' : '$') +
  (Math.abs(c) / 100).toLocaleString('en-US', {minimumFractionDigits: 2, maximumFractionDigits: 2});
const today = () => new Date().toISOString().slice(0, 10);
const STATE_CHIP = {active: 'good', target_reached: 'warn', passed: 'good', awaiting_credentials: '', breached: 'bad',
  closed: 'bad', expired: 'bad', refunded: ''};
const ENDED = ['breached', 'closed', 'expired', 'refunded'];
const chip = (s, cls) => h('span', {class: 'chip ' + (cls ?? STATE_CHIP[s] ?? '')}, String(s ?? '-').replaceAll('_', ' '));
function table(cols, rows, onclick) {
  // cols: [{k, t, n (numeric), f (row) -> node/text}]
  if (!rows.length) return h('div', {class: 'card empty'}, 'Nothing here yet.');
  return h('table', {class: 'stack'},
    h('thead', {}, h('tr', {}, cols.map(c => h('th', {class: c.n ? 'n' : ''}, c.t)))),
    h('tbody', {}, rows.map(r => h('tr', {class: onclick ? 'click' : '', onclick: onclick ? () => onclick(r) : null},
      cols.map(c => h('td', {class: c.n ? 'n' : '', 'data-k': c.t}, c.f ? c.f(r) : (r[c.k] ?? '-')))))));
}
function field(label, input) { return h('div', {}, h('label', {}, label), input); }
function input(name, value, attrs = {}) { return h('input', Object.assign({name, value: value ?? ''}, attrs)); }
function select(name, options, value) {
  return h('select', {name}, options.map(o => {
    const [v, t] = Array.isArray(o) ? o : [o, o];
    return h('option', {value: v, selected: String(v) === String(value ?? '') ? true : null}, t);
  }));
}
function formValues(form) {
  const out = {};
  for (const el of form.querySelectorAll('input, select, textarea')) {
    if (!el.name) continue;
    if (el.type === 'checkbox') out[el.name] = el.checked;
    else if (el.type === 'file') continue;
    else out[el.name] = el.value === '' ? null : el.value;
  }
  return out;
}
let FIRMS = {};
let ACCOUNTS = [];
async function loadRefs() {
  [FIRMS, ACCOUNTS] = await Promise.all([get('/api/firms'), get('/api/accounts')]);
}
const firmOpts = () => [['', '(choose)']].concat(Object.entries(FIRMS).map(([k, f]) => [k, f.name]));
const productOpts = (firm) => [['', '(choose)']].concat(Object.entries((FIRMS[firm] || {}).products || {})
  .map(([k, p]) => [k, p.name]));
const accountOpts = () => [['', '(none / new)']].concat(ACCOUNTS.map(a =>
  [a.id, `#${a.id} ${a.firm_name} ${a.login || '(no login)'} ${a.phase} ${a.state}`]));
const methodOpts = ['card', 'crypto', 'bank', 'wallet', 'other'];
const firstFirm = () => Object.keys(FIRMS)[0] || '';
const currencyOpts = ['USD', 'EUR', 'USDT', 'USDC', 'BTC'];

// ── pages ───────────────────────────────────────────────────────────────────────────────────────────────────────
const PAGES = {};

PAGES.home = async (m) => {
  const home = await get('/api/home');
  m.append(h('h2', {}, 'Today'));
  const urgent = home.alerts.filter(a => a.severity === 'urgent');
  m.append(h('div', {class: 'cards'},
    h('div', {class: 'card'}, h('h4', {}, 'Needs you'),
      h('div', {class: 'big'}, String(home.inbox_open + urgent.length)),
      h('div', {class: 'small muted'}, `${home.inbox_open} to confirm in the inbox, ${urgent.length} urgent`)),
    h('div', {class: 'card'}, h('h4', {}, `Money ${home.year} (confirmed)`),
      h('div', {class: 'big'}, eur(home.net_eur_cents)),
      h('div', {class: 'small muted'}, `payouts ${eur(home.income_eur_cents)}, fees ${eur(home.fees_eur_cents)}`)),
  ));
  m.append(h('h3', {}, 'Alerts'));
  if (!home.alerts.length) m.append(h('div', {class: 'card empty'}, 'Nothing needs attention.'));
  for (const a of home.alerts) {
    m.append(h('div', {class: 'card sev-' + a.severity, style: 'margin-bottom:8px'},
      h('div', {class: 'row'}, h('b', {}, a.title), h('span', {class: 'spacer'}), chip(a.severity,
        a.severity === 'urgent' ? 'bad' : a.severity === 'digest' ? 'warn' : ''),
        a.severity === 'urgent' ? h('button', {class: 'small', onclick: async () => {
          await act(() => post(`/api/alerts/${encodeURIComponent(a.key)}/ack`), 'acknowledged'); route(); }}, 'OK') : null),
      a.body ? h('div', {class: 'small muted'}, a.body) : null));
  }
};

PAGES.inbox = async (m) => {
  await loadRefs();
  const items = await get('/api/inbox');
  const picked = new Set();
  m.append(h('div', {class: 'row'}, h('h2', {}, `Inbox (${items.length})`), h('span', {class: 'spacer'}),
    h('button', {onclick: async () => {
      if (!picked.size) return toast('tick the items first');
      const res = await act(() => post('/api/inbox/accept-many', {ids: [...picked]}));
      const bad = res.filter(r => !r.ok);
      toast(`${res.length - bad.length} accepted` + (bad.length ? `, ${bad.length} need editing` : '')); route();
    }}, 'Accept ticked')));
  m.append(h('p', {class: 'muted small'}, 'Everything the app found in your emails. Nothing is in the books until you ' +
    'accept it. Check the fields, fix what is wrong, then Accept.'));
  if (!items.length) m.append(h('div', {class: 'card empty'}, 'The inbox is empty.'));
  for (const it of items) m.append(inboxCard(it, picked));
};

function inboxCard(it, picked) {
  const p = it.payload;
  let kind = it.kind;
  const box = h('div', {});
  const form = h('form', {onsubmit: (e) => e.preventDefault()});
  function render() {
    form.replaceChildren(...fieldsFor(kind, p));
  }
  const kindSel = it.kind === 'unknown_mail' ? select('as_kind', [['unknown_mail', 'What is it?'],
    ['purchase', 'A challenge purchase'], ['payment_in', 'Money received (payout, refund)'],
    ['payment_out', 'Another fee paid'], ['account_new', 'Login credentials'], ['lifecycle', 'Passed / breached']],
    'unknown_mail') : null;
  if (kindSel) kindSel.addEventListener('change', () => { kind = kindSel.value; render(); });
  render();
  const conf = it.confidence === null || it.confidence === undefined ? '' : ` · confidence ${Math.round(it.confidence * 100)}%`;
  box.append(h('div', {class: 'card', style: 'margin-bottom:10px'},
    h('div', {class: 'row'}, h('input', {type: 'checkbox', style: 'width:auto', onchange: (e) =>
      e.target.checked ? picked.add(it.id) : picked.delete(it.id)}), h('b', {}, it.summary || it.kind)),
    p.ai ? h('div', {}, p.ai.decided_by === 'review' ? chip('needs review', 'warn') :
      chip(`AI-suggested · ${p.ai.model} (${p.ai.decided_by} tier)`, 'warn'),
      p.ai.reason ? h('span', {class: 'small muted'}, ' ' + p.ai.reason) : null,
      p.ai.why ? h('span', {class: 'small muted'}, ' ' + p.ai.why) : null) : null,
    h('div', {class: 'small muted'}, `${it.kind.replace('_', ' ')} · from ${it.source}${conf}` +
      (p.gmail_from ? ` · ${p.gmail_from}` : '') + (p.gmail_subject ? ` · "${p.gmail_subject}"` : '')),
    p.all_amounts && p.all_amounts.length ? h('div', {class: 'small muted'}, 'amounts in the mail: ' + p.all_amounts.join(', ')) : null,
    p.receipt_ids && p.receipt_ids.length ? h('div', {class: 'small'}, 'receipts: ',
      p.receipt_ids.map(r => h('a', {href: `/api/receipts/${r}`, style: 'margin-right:8px'}, `#${r}`))) : null,
    kindSel, form,
    h('div', {class: 'row', style: 'margin-top:10px'},
      h('button', {class: 'primary', onclick: async () => {
        if (kind === 'unknown_mail') return toast('choose what this is first');
        const v = formValues(form);
        for (const k of ['size_usd', 'account_id', 'purchase_id', 'parent_account_id', 'quantity'])
          if (v[k] !== undefined && v[k] !== null) v[k] = Number(v[k]);
        await act(() => post(`/api/inbox/${it.id}/accept`, {payload: v, as_kind: kind !== it.kind ? kind : null}), 'accepted');
        route();
      }}, 'Accept'),
      h('button', {onclick: async () => { await act(() => post(`/api/inbox/${it.id}/snooze?days=3`), 'snoozed'); route(); }}, 'Later'),
      h('button', {class: 'danger', onclick: async () => { await act(() => post(`/api/inbox/${it.id}/reject`), 'rejected'); route(); }}, 'Not this'))));
  return box;
}

function fieldsFor(kind, p) {
  const F = [];
  const firm = () => field('Firm', select('firm_key', firmOpts(), p.firm_key));
  if (kind === 'purchase') {
    F.push(h('div', {class: 'grid3'}, firm(), field('Product', select('product_key', productOpts(p.firm_key || firstFirm()), p.product_key)),
      field('Size $', input('size_usd', p.size_usd, {type: 'number'}))));
    F.push(h('div', {class: 'grid3'}, field('Paid on', input('paid_on', p.paid_on, {type: 'date'})),
      field('Amount', input('amount', p.amount)), field('Currency', select('currency', currencyOpts, p.currency || 'USD'))));
    F.push(h('div', {class: 'grid3'}, field('Method', select('method', methodOpts, p.method || 'card')),
      field('Add-on part of it (e.g. 100% split)', input('addon_amount', p.addon_amount)),
      field('Order ref', input('order_ref', p.order_ref))));
    F.push(h('div', {class: 'grid2'}, field('Accounts in this order', input('quantity', p.quantity || 1, {type: 'number'})),
      field('EUR actually charged (card statement)', input('eur_actual', p.eur_actual))));
  } else if (kind === 'payment_in' || kind === 'payment_out') {
    F.push(h('div', {class: 'grid3'}, firm(), field('Received / paid on', input('paid_on', p.paid_on, {type: 'date'})),
      field('Amount that arrived / was paid', input('amount', p.amount))));
    F.push(h('div', {class: 'grid3'}, field('Currency', select('currency', currencyOpts, p.currency || 'USD')),
      field('Method', select('method', methodOpts, p.method || (kind === 'payment_in' ? 'bank' : 'card'))),
      field('What', select('category', kind === 'payment_in' ? ['payout', 'refund', 'other_income'] :
        ['other_fee', 'reset_addon', 'challenge_fee'], p.category))));
    if (kind === 'payment_in') F.push(h('div', {class: 'grid3'},
      field('Gross before fees (optional)', input('gross', p.gross)), field('Payout fee (optional)', input('fee', p.fee)),
      field('Account', select('account_id', accountOpts(), p.account_id))));
    else F.push(h('div', {class: 'grid2'}, field('Account', select('account_id', accountOpts(), p.account_id)),
      field('EUR actually charged', input('eur_actual', p.eur_actual))));
  } else if (kind === 'account_new') {
    F.push(h('div', {class: 'grid3'}, firm(), field('Login', input('login', p.login)), field('Server', input('server', p.server))));
    F.push(h('div', {class: 'grid3'}, field('Phase', select('phase', ['evaluation', 'verification', 'funded'], p.phase)),
      field('Size $', input('size_usd', p.size_usd, {type: 'number'}))));
    F.push(h('div', {class: 'grid2'}, field('Fill this waiting account', select('account_id', accountOpts(), p.account_id)),
      field('Funded from (evaluation)', select('parent_account_id', accountOpts(), p.parent_account_id))));
  } else if (kind === 'lifecycle') {
    F.push(h('div', {class: 'grid3'}, field('Account', select('account_id', accountOpts(), p.account_id)),
      field('What happened', select('event', ['target_reached', 'passed', 'active', 'breached', 'closed', 'expired'],
        p.event)), field('When', input('at', (p.at || '').slice(0, 10), {type: 'date'}))));
    F.push(field('Note', input('reason', p.reason || p.detail)));
  } else {
    F.push(h('div', {class: 'small muted'}, 'Pick what this email is above; the fields follow.'));
  }
  return F;
}

PAGES.accounts = async (m) => {
  await loadRefs();
  const ch = await get('/api/chains');
  m.append(h('div', {class: 'row'}, h('h2', {}, 'Accounts'), h('span', {class: 'spacer'}),
    h('button', {onclick: () => addAccountForm(m)}, 'Add by hand')));
  m.append(h('p', {class: 'muted small'}, 'One row per purchase and everything it became. Click a row for its history.'));
  const open = ch.filter(c => !ENDED.includes(c.state));
  const ended = ch.filter(c => !open.includes(c));
  const cols = [
    {t: 'Firm', f: c => `${c.firm_name}${c.purchase && c.purchase.product_key ? ' · ' + ((FIRMS[c.firm_key] || {}).products || {})[c.purchase.product_key]?.name : ''}`},
    {t: 'Size', n: 1, f: c => c.size_usd ? `${c.size_usd / 1000}K` : '-'},
    {t: 'Login', f: c => c.login || '-'},
    {t: 'State', f: c => h('span', {}, chip(c.phase, ''), ' ', chip(c.state))},
    {t: 'Fees', n: 1, f: c => usd(c.fees_usd_cents)},
    {t: 'Payouts', n: 1, f: c => usd(c.payouts_usd_cents)},
    {t: 'Net', n: 1, f: c => usd(c.payouts_usd_cents - c.fees_usd_cents)},
  ];
  const detail = h('div', {});
  const pick = (c) => { const a = c.accounts[c.accounts.length - 1]; if (a) accountDetail(detail, a.id); };
  m.append(table(cols, open, pick), detail);
  if (ended.length) m.append(h('details', {}, h('summary', {}, `Ended (${ended.length})`), table(cols, ended, pick)));
};

async function accountDetail(box, id) {
  const a = await get(`/api/accounts/${id}`);
  box.replaceChildren(h('div', {class: 'card', style: 'margin:12px 0'},
    h('div', {class: 'row'}, h('h3', {style: 'margin:0'}, `#${a.id} ${(FIRMS[a.firm_key] || {}).name || a.firm_key} ${a.login || ''}`),
      chip(a.phase, ''), chip(a.state), h('span', {class: 'spacer'}), h('button', {onclick: () => box.replaceChildren()}, 'Close')),
    h('div', {class: 'small muted'}, `size ${a.size_usd || '-'} · opened ${a.opened_on || '-'}` +
      (a.server ? ` · server ${a.server}` : '') + (a.label ? ` · ${a.label}` : '')),
    stateForm(a),
    h('h3', {}, 'History'), table([{t: 'When', f: e => (e.occurred_at || '').slice(0, 16).replace('T', ' ')}, {t: 'What', k: 'kind'},
      {t: 'From', k: 'source'}, {t: 'Detail', f: e => h('span', {class: 'small mono'}, e.detail_json)}], a.events),
    h('h3', {}, 'Money'), table([{t: 'Date', k: 'paid_on'}, {t: 'Direction', k: 'direction'},
      {t: 'Amount', n: 1, f: p => `${p.amount_orig} ${p.currency}`}, {t: 'Status', f: p => chip(p.status, p.status === 'confirmed' ? 'good' : '')}], a.payments)));
  box.scrollIntoView({behavior: 'smooth'});
}

function stateForm(a) {
  const f = h('form', {class: 'row', style: 'margin-top:8px', onsubmit: async (e) => {
    e.preventDefault(); const v = formValues(f);
    await act(() => patch(`/api/accounts/${a.id}`, v), 'saved'); route();
  }},
  h('div', {style: 'min-width:160px'}, select('state', ['awaiting_credentials', 'active', 'target_reached', 'passed',
    'breached', 'closed', 'expired', 'refunded'], a.state)),
  h('div', {style: 'flex:1;min-width:160px'}, input('reason', '', {placeholder: 'why (optional)'})),
  h('button', {type: 'submit'}, 'Save'));
  return f;
}

function addAccountForm(m) {
  const f = h('form', {class: 'card', style: 'margin:12px 0', onsubmit: async (e) => {
    e.preventDefault(); const v = formValues(f);
    if (v.size_usd) v.size_usd = Number(v.size_usd);
    for (const k of ['purchase_id', 'parent_account_id']) if (v[k]) v[k] = Number(v[k]);
    await act(() => post('/api/accounts', v), 'account added'); route();
  }},
  h('h3', {style: 'margin-top:0'}, 'Add an account by hand'),
  h('div', {class: 'grid3'}, field('Firm', select('firm_key', firmOpts(), firstFirm())), field('Login', input('login')),
    field('Server', input('server'))),
  h('div', {class: 'grid3'}, field('Phase', select('phase', ['evaluation', 'verification', 'funded'], 'evaluation')),
    field('State', select('state', ['active', 'awaiting_credentials', 'passed'], 'active')),
    field('Label', input('label'))),
  h('div', {class: 'grid3'}, field('Size $', input('size_usd', 25000, {type: 'number'})), field('Opened on', input('opened_on', today(), {type: 'date'})),
    field('Funded from', select('parent_account_id', accountOpts(), ''))),
  h('div', {class: 'row', style: 'margin-top:10px'}, h('button', {class: 'primary', type: 'submit'}, 'Add')));
  m.prepend(f);
}

PAGES.books = async (m, q) => {
  await loadRefs();
  const year = Number(q.get('year') || new Date().getFullYear());
  const [yv, pays] = await Promise.all([get(`/api/books/${year}`), get(`/api/payments?year=${year}`)]);
  const t = yv.totals;
  m.append(h('div', {class: 'row'}, h('h2', {}, `Books ${year}`), h('span', {class: 'spacer'}),
    select('year', [year - 1, year, year + 1].map(y => [y, String(y)]), year)));
  m.querySelector('select[name=year]').addEventListener('change', (e) => { location.hash = `#books?year=${e.target.value}`; });
  m.append(h('div', {class: 'cards'},
    h('div', {class: 'card'}, h('h4', {}, 'Fees paid'), h('div', {class: 'big'}, eur(t.fees_eur_cents))),
    h('div', {class: 'card'}, h('h4', {}, 'Payouts received'), h('div', {class: 'big'}, eur(t.income_eur_cents))),
    h('div', {class: 'card'}, h('h4', {}, 'Net'), h('div', {class: 'big'}, eur(t.net_eur_cents))),
    h('div', {class: 'card'}, h('h4', {}, 'Export for the tax return'),
      h('div', {class: 'row'}, h('a', {class: 'btn', href: `/api/export/${year}.csv?variant=de`}, 'Excel (DE)'),
        h('a', {class: 'btn', href: `/api/export/${year}.csv`}, 'CSV'),
        h('a', {class: 'btn', href: `/api/export/${year}/summary.html`, target: '_blank'}, 'Summary'),
        h('a', {class: 'btn', href: `/api/export/${year}/bundle.zip`}, 'All + receipts')))));
  const pr = yv.problems;
  if (pr.unconfirmed.length || pr.no_receipt.length || pr.pending_fx.length)
    m.append(h('div', {class: 'card sev-digest', style: 'margin-top:12px'}, h('b', {}, 'Still open for this year'),
      h('div', {class: 'small'}, `${pr.unconfirmed.length} unconfirmed, ${pr.no_receipt.length} without a receipt, ` +
        `${pr.pending_fx.length} waiting for an ECB rate, ${pr.inbox_open} inbox item(s)`)));
  const cats = Object.entries(t.by_category);
  if (cats.length) {
    m.append(h('h3', {}, 'By category'), table([{t: 'Category', f: r => r[0].replaceAll('_', ' ')}, {t: 'Lines', n: 1, f: r => r[1].n},
      {t: 'USD', n: 1, f: r => usd(r[1].usd_cents)}, {t: 'EUR', n: 1, f: r => eur(r[1].eur_cents)}], cats));
    const months = {};
    for (const p of pays.filter(p => p.status === 'confirmed')) {
      const mo = p.paid_on.slice(0, 7); months[mo] = (months[mo] || 0) + (p.direction === 'in' ? 1 : -1) * (p.eur_used_cents || 0);
    }
    const ks = Object.keys(months).sort();
    const cv = h('canvas', {class: 'chart'});
    m.append(h('h3', {}, 'Net by month (EUR)'), h('div', {class: 'card'}, cv));
    requestAnimationFrame(() => Charts.bars(cv, ks.map(k => k.slice(5)), ks.map(k => months[k] / 100)));
  }
  m.append(h('div', {class: 'row', style: 'margin-top:16px'}, h('h3', {style: 'margin:0'}, 'Payments'), h('span', {class: 'spacer'}),
    h('button', {onclick: () => paymentForm(m)}, 'Add a payment'),
    h('button', {onclick: async () => { await act(() => post('/api/fx/refresh'), 'ECB rates updated'); route(); }}, 'Update ECB rates')));
  m.append(table([
    {t: 'Date', k: 'paid_on'}, {t: 'In/out', f: p => p.direction === 'in' ? 'in' : 'out'},
    {t: 'What', f: p => p.lines.map(l => l.category.replaceAll('_', ' ')).join(', ')},
    {t: 'Firm', f: p => (FIRMS[p.counterparty_firm] || {}).name || p.counterparty_firm || '-'},
    {t: 'Amount', n: 1, f: p => `${p.amount_orig} ${p.currency}`},
    {t: 'EUR', n: 1, f: p => eur(p.eur_used_cents) + (p.eur_cents_actual !== null ? ' (actual)' : p.fx_rate_date ? '' : ' (rate pending)')},
    {t: 'Method', k: 'method'},
    {t: 'Receipt', f: p => p.receipts.length ? p.receipts.map(r => h('a', {href: `/api/receipts/${r.id}`, style: 'margin-right:6px'}, 'file')) :
      h('span', {class: 'chip warn'}, 'none')},
    {t: 'Status', f: p => h('span', {}, chip(p.status, p.status === 'confirmed' ? 'good' : p.status === 'void' ? 'bad' : 'warn'),
      p.status === 'proposed' ? h('button', {class: 'small', onclick: async (e) => { e.stopPropagation();
        await act(() => post(`/api/payments/${p.id}/confirm`), 'confirmed'); route(); }}, 'Confirm') : null,
      p.status !== 'void' ? h('button', {class: 'small danger', onclick: async (e) => { e.stopPropagation();
        const why = prompt('Why is this payment void?'); if (!why) return;
        await act(() => post(`/api/payments/${p.id}/void`, {reason: why}), 'voided'); route(); }}, 'Void') : null)},
  ], pays));
};

function paymentForm(m) {
  const cryptoBox = h('div', {hidden: true}, h('div', {class: 'grid3'}, field('Coin USD rate (empty for USDT/USDC = 1)', input('coin_usd_rate')),
    field('Network', input('network', '', {placeholder: 'TRC20, ERC20, BTC'})), field('Wallet address (public)', input('wallet_address'))),
    h('div', {class: 'grid2'}, field('Tx hash', input('tx_hash')), field('Network fee (coin)', input('network_fee'))));
  const f = h('form', {class: 'card', style: 'margin:12px 0', onsubmit: async (e) => {
    e.preventDefault(); const v = formValues(f);
    const lines = [{category: v.category, amount: v.fee ? v.gross || null : null, account_id: v.account_id ? Number(v.account_id) : null,
      description: v.description}];
    if (v.fee) lines.push({category: 'payout_fee', amount: '-' + String(v.fee).replace('-', ''), account_id: lines[0].account_id});
    let receipt_ids = [];
    const file = f.querySelector('input[type=file]').files[0];
    if (file) { const fd = new FormData(); fd.append('file', file); fd.append('year', (v.paid_on || '').slice(0, 4));
      receipt_ids = [(await act(() => api('POST', '/api/receipts', fd))).id]; }
    const body = {direction: v.direction, paid_on: v.paid_on, method: v.method, currency: v.currency, amount: v.amount, lines,
      counterparty_firm: v.firm_key, reference: v.reference, eur_actual: v.eur_actual, note: v.note, receipt_ids, confirm: true,
      crypto: v.method === 'crypto' ? {coin_usd_rate: v.coin_usd_rate, network: v.network, wallet_address: v.wallet_address,
        tx_hash: v.tx_hash, network_fee: v.network_fee} : null};
    await act(() => post('/api/payments', body), 'payment booked'); route();
  }},
  h('h3', {style: 'margin-top:0'}, 'Add a payment'),
  h('div', {class: 'grid3'}, field('Direction', select('direction', [['out', 'I paid'], ['in', 'I received']], 'out')),
    field('Date (as on the statement)', input('paid_on', today(), {type: 'date'})), field('Firm', select('firm_key', firmOpts(), ''))),
  h('div', {class: 'grid3'}, field('Amount', input('amount', '', {required: true})), field('Currency', select('currency', currencyOpts, 'USD')),
    field('Method', select('method', methodOpts, 'card'))),
  h('div', {class: 'grid3'}, field('What', select('category', ['challenge_fee', 'reset_addon', 'other_fee', 'payout',
    'refund', 'other_income'], 'challenge_fee')), field('Account', select('account_id', accountOpts(), '')), field('Description', input('description'))),
  h('div', {class: 'grid3'}, field('Payout: gross before fees', input('gross')), field('Payout: fee taken', input('fee')),
    field('EUR actually charged (card)', input('eur_actual'))),
  cryptoBox,
  h('div', {class: 'grid2'}, field('Reference', input('reference')), field('Receipt (PDF or image)', h('input', {type: 'file', accept: '.pdf,image/*'}))),
  field('Note', input('note')),
  h('div', {class: 'row', style: 'margin-top:10px'}, h('button', {class: 'primary', type: 'submit'}, 'Book it')));
  f.querySelector('select[name=method]').addEventListener('change', (e) => { cryptoBox.hidden = e.target.value !== 'crypto'; });
  m.prepend(f);
}

PAGES.health = async (m) => {
  const hl = await get('/api/health');
  m.append(h('h2', {}, 'Health'));
  m.append(table([{t: 'Job', k: 'name'}, {t: 'Last ok', f: j => (j.last_ok || '-').replace('T', ' ').slice(0, 19)},
    {t: 'Last error', f: j => j.last_error ? h('span', {class: 'small'}, `${(j.last_error_at || '').slice(0, 16)} ${j.last_error}`) : '-'},
    {t: 'Took', n: 1, f: j => j.last_duration_s ? j.last_duration_s.toFixed(1) + ' s' : '-'}], hl.jobs));
  m.append(h('div', {class: 'cards', style: 'margin-top:12px'},
    h('div', {class: 'card'}, h('h4', {}, 'Gmail'), hl.mail ? [h('div', {}, `label ${hl.mail.label_name}`),
      h('div', {class: 'small'}, `last sync ${hl.mail.last_sync_at || 'never'}; backfill ` +
        (hl.mail.backfill_done_at ? 'done' : `running (${hl.mail.backfill_count || 0} mails)`)),
      hl.mail.token_error ? h('div', {class: 'small chip bad'}, hl.mail.token_error) : null] : 'not set up'),
    h('div', {class: 'card'}, h('h4', {}, 'Backup to Drive'), hl.backup ? h('div', {}, `${hl.backup.ok ? 'ok' : 'FAILED'} ` +
      `${(hl.backup.finished_at || '').slice(0, 16)} ${hl.backup.error || ''}`) : 'never ran'),
    h('div', {class: 'card'}, h('h4', {}, 'ECB rates'), `newest ${hl.fx.newest || 'none'}` + (hl.fx.stale_days !== null ? ` (${hl.fx.stale_days} d)` : '')),
    h('div', {class: 'card'}, h('h4', {}, 'Telegram'), hl.telegram ? `${hl.telegram.ok ? 'last send ok' : 'last send failed'} ` +
      `${(hl.telegram.at || '').slice(0, 16)}` : 'nothing sent yet',
      h('div', {}, h('button', {class: 'small', onclick: () => act(() => post('/api/telegram/test'), 'sent')}, 'Send a test'))),
    h('div', {class: 'card'}, h('h4', {}, 'AI tiers'), hl.ai.enabled ? h('div', {}, `${hl.ai.calls} call(s), ` +
      `$${hl.ai.cost_usd.toFixed(4)}`) : 'off (no API key)', hl.ai.by_tier.map(t => h('div', {class: 'small'},
      `${t.tier}: ${t.calls} ${t.ok ? 'accepted' : 'rejected'}`))),
    h('div', {class: 'card'}, h('h4', {}, 'Data'), h('div', {class: 'small mono'}, hl.data_dir))));
  m.append(h('h3', {}, `Secrets (keyring: ${hl.keyring})`));
  m.append(h('p', {class: 'small muted'}, 'Where each secret comes from. Values are never shown.'));
  m.append(table([{t: 'Secret', k: 'name'}, {t: 'Variable', f: r => h('span', {class: 'mono small'}, r.env)},
    {t: 'Source', f: r => chip(r.source, r.set ? 'good' : '')}, {t: 'Set', f: r => r.set ? 'yes' : 'no'},
    {t: 'Writable', f: r => r.writable ? 'yes' : 'no'}, {t: 'Note', f: r => r.detail || ''}], hl.secrets));
  m.append(h('div', {class: 'row', style: 'margin-top:12px'},
    h('button', {type: 'button', onclick: async () => { await act(() => post('/api/alerts/evaluate'), 'alerts re-checked'); }},
      'Re-check alerts')));
};

// ── router ──────────────────────────────────────────────────────────────────────────────────────────────────────
async function route() {
  const [name, qs] = (location.hash.slice(1) || 'home').split('?');
  const page = PAGES[name] ? name : 'home';
  for (const a of document.querySelectorAll('#tabs a')) a.classList.toggle('on', a.getAttribute('href') === '#' + page);
  const m = document.getElementById('main');
  m.replaceChildren(h('div', {class: 'muted'}, 'Loading...'));
  const box = h('div', {});
  try { await PAGES[page](box, new URLSearchParams(qs || '')); m.replaceChildren(box); }
  catch (e) { m.replaceChildren(h('div', {class: 'card sev-urgent'}, 'Could not load: ' + e.message)); }
  get('/api/home').then(hm => { const b = document.getElementById('inbox-badge'); b.hidden = !hm.inbox_open; b.textContent = hm.inbox_open; }).catch(() => {});
}
window.addEventListener('hashchange', route);
get('/api/session').then(s => { document.getElementById('demo-banner').hidden = !s.demo; }).catch(() => {});
document.getElementById('logout').addEventListener('click', async () => { await post('/api/logout'); location.href = '/login'; });
route();
