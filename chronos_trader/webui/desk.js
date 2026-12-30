/* The trading desk. Loaded after the terminal's own script and uses its
   helpers ($, fmt, toast, openViewer). Every value comes from /api; when there
   is no data the section says so. */
'use strict';
(() => {
/* ---------------- text: everything is escaped unless made by h`` ---------- */
class Html { constructor(s) { this.s = s; } toString() { return this.s; } }
const put = v => v instanceof Html ? v.s : Array.isArray(v) ? v.map(put).join('')
  : v == null || v === false ? '' : esc(v);
const h = (t, ...v) => new Html(t.reduce((a, s, i) => a + put(v[i - 1]) + s));

async function api(path, body, method) {
  const r = await fetch('/api/v2/' + path, { method: method || (body ? 'POST' : 'GET'),
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined });
  if (r.status === 401) { location.href = '/login'; }
  const d = await r.json();
  if (!r.ok) {
    const e = d.detail || d.error || `error ${r.status}`;
    throw new Error(Array.isArray(e) ? e.map(x => `${x.loc.at(-1)}: ${x.msg}`).join('; ') : e);
  }
  return d;
}

/* ---------------- small pieces ---------------- */
const num = (x, d = 2) => x == null ? '--' : Number(x).toLocaleString(undefined,
  { minimumFractionDigits: d, maximumFractionDigits: d });
const pct = (x, d = 0) => x == null ? '--' : num(100 * x, d) + '%';
const signed = (x, d = 2, u = '') => x == null ? '--' : (x > 0 ? '+' : '') + num(x, d) + u;
const usd = x => x == null ? '--' : (x > 0 ? '+' : x < 0 ? '-' : '') + '$' + num(Math.abs(x));
const words = s => String(s || '').replace(/_/g, ' ');
const at = t => t ? new Date(t * 1000).toLocaleString() : '--';
const ago = t => { if (!t) return 'never'; const s = Math.max(0, Date.now() / 1000 - t);
  return s < 90 ? Math.round(s) + ' s ago' : s < 5400 ? Math.round(s / 60) + ' min ago'
    : s < 172800 ? Math.round(s / 3600) + ' h ago' : Math.round(s / 86400) + ' days ago'; };
const none = t => h`<div class="none">${t}</div>`;
const tag = (t, k = '') => h`<span class="tag ${k}">${t}</span>`;
const side = s => h`<b class="${s === 'BUY' ? 'up' : 'down'}">${s}</b>`;
const sign = (x, d, u) => h`<span class="${x > 0 ? 'up' : x < 0 ? 'down' : ''}">${signed(x, d, u)}</span>`;
const source = s => s === 'SIMULATED' ? tag('SIMULATED', 'bad') : s || '--';
const tile = (l, v) => h`<div class="tile"><b>${v}</b><span>${l}</span></div>`;
const kv = o => h`<div class="kv">${Object.entries(o).map(([k, v]) =>
  h`<div><span>${k}</span> ${v}</div>`)}</div>`;
const btn = (t, act, arg = '', cls = '') =>
  h`<button class="${cls}" data-act="${act}" data-arg="${arg}">${t}</button>`;
const list = a => h`<ul>${(a || []).map(x => h`<li>${x}</li>`)}</ul>`;
/* columns: [title, row => cell, numeric?] */
const table = (rows, cols, empty) => !rows.length ? none(empty) : h`<div class="tw"><table><thead><tr>
  ${cols.map(c => h`<th class="${c[2] ? 'num' : ''}">${c[0]}</th>`)}</tr></thead><tbody>
  ${rows.map(r => h`<tr>${cols.map(c => h`<td class="${c[2] ? 'num' : ''}">${c[1](r)}</td>`)}</tr>`)}
  </tbody></table></div>`;
const STATE = { confirmed: 'good', filled: 'good', closed: 'info', potential: 'amber',
  awaiting_approval: 'amber', queued: 'amber', sent: 'amber', approved: 'amber', submitting: 'amber',
  blocked: 'bad', failed: 'bad', unknown: 'bad', invalidated: 'bad' };
const state = s => tag(words(s), STATE[s] || '');

/* one line with optional band; hover shows the values; the table is the fallback */
const charts = {};
let chartNo = 0;
function line(points, { band, unit = '', label, x = i => i + 1, zero = true }) {
  if (points.length < 2) return '';
  const W = 860, H = 200, L = 58, R = 12, T = 10, B = 22, id = 'c' + chartNo++;
  const all = [...points, ...(band ? band.flat() : []), ...(zero ? [0] : [])];
  let lo = Math.min(...all), hi = Math.max(...all);
  if (hi === lo) hi = lo + 1;
  const X = i => L + (W - L - R) * i / (points.length - 1);
  const Y = v => T + (H - T - B) * (1 - (v - lo) / (hi - lo));
  const path = a => a.map((v, i) => `${i ? 'L' : 'M'}${X(i).toFixed(1)} ${Y(v).toFixed(1)}`).join('');
  charts[id] = { points, band, unit, x, X, L, W, R };
  const grid = (zero ? [lo, 0, hi] : [lo, hi]).filter((v, i, a) => a.indexOf(v) === i &&
    (!zero || v === 0 || Math.abs(Y(v) - Y(0)) > 14));
  return h`<div class="chart" data-chart="${id}"><svg viewBox="0 0 ${W} ${H}" role="img"
    aria-label="${label}">${grid.map(v => h`<line x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}"
      stroke="${v === 0 ? '#23405f' : '#16233c'}"/><text x="${L - 6}" y="${Y(v) + 3}" text-anchor="end"
      font-size="10" fill="#8ba3c4">${num(v, Math.abs(hi - lo) < 10 ? 1 : 0)}${unit}</text>`)}
    ${band ? h`<path d="${path(band.map(b => b[1]))}${band.map((b, i) => [i, b[0]]).reverse().map(([i, v]) =>
      `L${X(i).toFixed(1)} ${Y(v).toFixed(1)}`).join('')}Z" fill="#3987e5" opacity=".18"/>` : ''}
    <path d="${path(points)}" fill="none" stroke="#3987e5" stroke-width="2" stroke-linejoin="round"/>
    <text x="${L}" y="${H - 6}" font-size="10" fill="#8ba3c4">${x(0)}</text>
    <text x="${W - R}" y="${H - 6}" text-anchor="end" font-size="10" fill="#8ba3c4">${x(points.length - 1)}</text>
    <line class="cur" y1="${T}" y2="${H - B}" stroke="#8ba3c4" visibility="hidden"/></svg>
    <div class="tip"></div></div>`;
}
document.addEventListener('mousemove', e => {
  document.querySelectorAll('.chart .tip').forEach(t => { t.style.display = 'none'; });
  document.querySelectorAll('.chart .cur').forEach(c => c.setAttribute('visibility', 'hidden'));
  const el = e.target.closest && e.target.closest('[data-chart]'), c = el && charts[el.dataset.chart];
  if (!c) return;
  const box = el.getBoundingClientRect(), px = (e.clientX - box.left) * c.W / box.width;
  const n = c.points.length, i = Math.max(0, Math.min(n - 1,
    Math.round((px - c.L) / (c.W - c.L - c.R) * (n - 1))));
  const cur = el.querySelector('.cur'), tip = el.querySelector('.tip');
  cur.setAttribute('x1', c.X(i)); cur.setAttribute('x2', c.X(i)); cur.setAttribute('visibility', 'visible');
  tip.textContent = `${c.x(i)}: ${num(c.points[i])}${c.unit}` +
    (c.band ? ` (90% of runs: ${num(c.band[i][0])} to ${num(c.band[i][1])}${c.unit})` : '');
  tip.style.display = 'block';
  const left = c.X(i) * box.width / c.W;
  tip.style.left = Math.min(left + 8, box.width - tip.offsetWidth) + 'px';
});

/* ---------------- NSE India: to look at only ---------------- */
let nseStock = null, nseWatch = null;
const NSEAGE = r => tag({ closing: 'closing price', old: 'old', unknown: 'no time given' }[r.freshness] || r.freshness, r.freshness === 'closing' ? 'info' : r.freshness.startsWith('delayed') ? 'good' : 'amber');
function nseView(s) {
  const q = s.quote.records[0], p = s.history.records[0], a = s.actions.records[0], c = s.against.records[0], days = p ? p.values.days : [];
  const jump = p && /split or bonus/.test(p.validation), was = days.slice(-21, -1), mean = was.reduce((t, x) => t + (x.volume || 0), 0) / (was.length || 1);
  const why = [...new Set([s.quote, s.history, s.actions, s.against].map(x => x.error).filter(Boolean))];
  return h`<div class="card" id="i-stock"><b>${s.symbol}</b> ${q ? NSEAGE(q) : ''} ${btn('Hide', 'nsehide')}
    ${why.length ? h`<div class="note">${list(why)}</div>` : ''}
    ${q ? h`<div class="tiles">${tile('price', num(q.values.last))}${tile('today', sign(q.values.pct, 2, '%'))}${tile('52-week low', num(q.values.year_low))}${tile('52-week high', num(q.values.year_high))}
      ${c ? [tile('this stock, 12 months', sign(c.values.stock_pct, 1, '%')), tile(`${c.values.index}, 12 months`, sign(c.values.index_pct, 1, '%'))] : ''}
      ${was.length > 9 && mean && !jump ? tile('last day\'s volume against usual', num(days.at(-1).volume / mean, 1) + 'x') : ''}</div>
      <p class="meta">NSE's time: ${at(q.ts)}. ${q.validation === 'ok' ? '' : tag(q.validation, 'amber')} ${c && c.problems.length ? c.problems.join('; ') : ''}</p>` : ''}
    ${p ? h`<h3>Closing price, last 3 months</h3>${p.validation === 'ok' ? '' : h`<div class="note">${list(p.problems)}</div>`}${line(days.map(x => x.close), { zero: false, label: `Closing price of ${s.symbol}`, x: i => days[i].date })}
      <p class="meta">Old prices are not adjusted for splits and bonuses.</p>` : ''}
    ${a ? h`<h3>Splits, bonuses and dividends, last 12 months</h3>${table(a.values.actions, [['Date', x => x.date], ['Kind', x => words(x.kind).toLowerCase()], ['What', x => x.what]], 'None.')}` : ''}</div>`;
}

/* ---------------- India and international, in the same screens ---------------- */
let region = localStorage.getItem('region') || '';
const REGION = { '': 'All markets', in: 'India', out: 'International' };
const inRegion = symbol => !region || !!(WATCH.find(a => a.symbol === symbol) || {}).india === (region === 'in');
const regions = () => h`<div class="row" role="group" aria-label="Which markets">${Object.entries(REGION).map(([k, t]) =>
  h`<button data-act="region" data-arg="${k}" class="${k === region ? 'primary' : ''}" aria-pressed="${k === region}">${t}</button>`)}</div>`;
const nothing = t => region ? `${t} for ${REGION[region]}. Choose All markets to see the rest.` : `${t}.`;
const FITS = { with: ['Indian market agrees', 'good'], against: ['Indian market is against it', 'amber'],
  mixed: ['Indian market is mixed', ''], unknown: ['Indian market unknown', ''] };
const indiaTag = i => i && i.verdict ? tag(...FITS[i.verdict]) : '';
const indiaNote = i => i && i.verdict ? h`<div class="card">${indiaTag(i)} ${list(i.notes)}
  <p class="meta">Yahoo's daily prices${i.day ? ` of ${i.day}` : ''}, which can be late. For your information: Chronos does not block or choose a trade because of this.</p></div>` : '';
function indiaMarket(m) {
  if (!m) return h`<p class="meta">Prices of the Indian indexes are not here yet.</p>`;
  const way = x => ({ 1: 'rising', 0: 'no clear direction', '-1': 'falling' })[x];
  return h`<div class="tiles">${tile('NIFTY 50', num(m.nifty.last))}${tile('on the day', sign(m.nifty.pct, 2, '%'))}${tile('direction, 20 days', way(m.nifty.trend))}
    ${m.vix ? tile(`India VIX, ${m.vix.mood}`, num(m.vix.last)) : ''}</div>
    <details><summary>Indian sectors</summary>${table(m.sectors, [['Sector', s => s.name], ['On the day', s => sign(s.pct, 2, '%'), 1],
      ['20 trading days', s => sign(s.month_pct, 1, '%'), 1], ['Direction', s => way(s.trend)]], 'No sector prices.')}</details>
    <p class="meta">Yahoo's daily prices of ${m.nifty.day}, which can be late.</p>`;
}

/* ---------------- shared views ---------------- */
const mt5Results = (r, money) => r && r.closed ? h`<h3>Finished MT5 trades</h3>
  <div class="tiles">${tile('finished', r.closed)}${tile('won', r.won)}${tile(`result, ${money || 'account money'}`, sign(r.pnl))}
    ${r.unknown ? tile('result not known', r.unknown) : ''}</div>
  ${table(r.trades, [['Trade', t => h`${side(t.side)} <b>${t.symbol}</b> <span class="meta">${words(t.strategy)}</span>`], ['Opened', t => at(t.opened_at)],
    ['Closed', t => at(t.closed_at)], ['Entry', t => fmt(t.entry), 1], ['Exit', t => fmt(t.price), 1], ['Why it closed', t => t.reason || '--'],
    ['Result', t => sign(t.pnl), 1], ['In R', t => sign(t.r, 2, 'R'), 1], ['', t => btn('History', 'trace', t.trace_id)]], '')}
  <p class="meta">As MT5 reported it, with swap and commission.</p>` : '';
const cash = (x, money) => h`<span class="${x > 0 ? 'up' : x < 0 ? 'down' : ''}">${x == null ? '--' : money === 'USD' ? usd(x) : signed(x) + ' ' + (money || '')}</span>`;
const moneyRows = (rows, first, money) => table(rows, [first, ['Trades', r => r.trades, 1], ['Won', r => r.won, 1], ['Lost', r => r.lost, 1],
  ['Profit made', r => cash(r.profit, money), 1], ['Loss', r => cash(r.loss, money), 1], ['Result', r => h`<b>${cash(r.net, money)}</b>`, 1]], 'No finished trades yet.');
const moneyOf = (a, title) => h`<h3>${title}</h3>
  <div class="tiles">${tile('total profit made', cash(a.all.profit, a.currency))}${tile('total loss', cash(a.all.loss, a.currency))}
    ${tile('result', cash(a.all.net, a.currency))}${tile(`finished trades: ${a.all.won} won, ${a.all.lost} lost`, a.all.trades)}
    ${tile(`${a.open_trades} open now, not counted yet`, cash(a.open_pnl, a.currency))}${a.balance == null ? '' : tile('balance', '$' + num(a.balance))}</div>
  ${a.unknown ? h`<div class="note">${a.unknown} finished trade${a.unknown > 1 ? 's have' : ' has'} no known result and ${a.unknown > 1 ? 'are' : 'is'} not in these totals.</div>` : ''}
  ${Math.abs(a.not_listed || 0) >= 0.05 ? h`<div class="note">The balance also holds ${cash(a.not_listed, a.currency)} that is not in the list of finished trades.</div>` : ''}
  ${moneyRows(a.periods, ['When it closed', r => words(r.name)], a.currency)}
  <details><summary>By market</summary>${moneyRows(a.markets, ['Market', r => h`<b>${r.symbol}</b>`], a.currency)}</details>`;
/* An older bridge reports each trade's profit, not its price, so the price is worked out from the profit.
   An exchange rate of exactly 1 can also mean "not known": then no price is shown. */
const mt5Price = (p, money) => {
  if (p.price) return p.price;                       // bridge 2.20 and newer send it
  const type = (p.meta || {}).asset_type, known = p.fx !== 1 || p.symbol.endsWith('USD') || !['forex', 'index'].includes(type);
  return money === 'USD' && type && known && p.qty && p.fx ? p.entry + (p.side === 'BUY' ? 1 : -1) * p.pnl / (p.qty * p.fx) : null;
};
/* the broker's demo account, laid out like the paper one */
const mt5Account = (m, a, orders, auto) => {
  const opened = Object.fromEntries(orders.map(o => [o.id, (o.result || {}).created])), c = m.currency, some = m.positions.length || a.all.trades;
  return h`<h3>${m.demo === false ? 'MT5 REAL account' : 'MT5 demo account'}</h3>
    <p class="meta">${m.demo === false ? 'REAL money.' : 'The broker’s pretend money.'} ${auto ? `Chronos opens these trades by itself: ${m.results.auto} of 30 finished.` : 'You approve each order. Not part of the 30-trade paper test.'}</p>
    ${m.ready ? '' : h`<div class="note">MT5 is not answering: ${m.why}. ${m.last_report ? `These numbers are from ${ago(m.last_report)}.` : ''}</div>`}
    ${m.last_report ? h`<div class="tiles">${tile('equity', cash0(m.equity, c))}${tile('closed profit', cash(a.all.net, c))}
      ${tile('open profit', cash(a.open_pnl, c))}${tile(`finished trades: ${a.all.won} won, ${a.all.lost} lost`, a.all.trades)}</div>` : ''}
    ${some || m.last_report ? h`<h3>Open MT5 positions</h3>${table(m.positions, [['Position', p => h`${side(p.side)} <b>${p.symbol}</b>`], ['Quantity', p => fmt(p.qty), 1],
      ['Entry', p => fmt(p.entry), 1], ['Current', p => { const x = mt5Price(p, c); return x == null ? '--' : h`<b>${fmt(x)}</b>`; }, 1],
      ['Stop', p => fmt(p.sl), 1], ['Target', p => fmt(p.tp), 1], ['Profit', p => sign(p.pnl), 1],
      ['Opened', p => opened[p.id] ? ago(opened[p.id]) : '--'], ['', p => btn('Close', 'closemt5', p.id, 'danger')]], 'No open MT5 positions.')}` : ''}
    ${mt5Results(m.results, c)}`;
};
const paperJournal = d => h`<div class="tiles">${tile('trades', d.stats.total)}${tile('won', d.stats.wins)}${tile('lost', d.stats.losses)}
        ${tile('total', usd(d.stats.total_pnl))}</div>
      ${table(d.journal, [['Closed', t => at(t.closed_at)], ['Trade', t => h`${side(t.side)} <b>${t.symbol}</b>`],
        ['Entry', t => fmt(t.entry_price), 1], ['Exit', t => fmt(t.exit_price), 1], ['Result', t => sign(t.pnl), 1],
        ['R', t => t.r_multiple == null ? '--' : signed(t.r_multiple), 1], ['Costs', t => t.costs == null ? '--' : num(t.costs), 1],
        ['Why it closed', t => h`${t.close_reason}<div class="meta">${t.close_explanation}</div>`], ['By', t => t.placed_by]], 'No closed trades yet.')}`;
const paperAccount = (d, s, old) => h`<h3>${old ? 'Old paper account' : 'Paper account'}</h3><p class="meta">Pretend money, only inside Chronos. ${old
        ? 'No new automatic trades: those go to MT5. The open ones run until they close.' : 'Chronos opens these trades by itself.'}</p>
      <div class="tiles">${tile('balance', '$' + num(d.balance))}${tile('equity', '$' + num(d.equity))}
        ${tile('started with', '$' + num(d.start_balance))}${tile('closed profit', usd(d.total_pnl))}
        ${tile('costs paid', '$' + num(d.costs))}${tile('deepest drop', d.overall.trades ? num(d.overall.max_drawdown_r, 1) + 'R' : '--')}</div>
      ${d.curve.length > 1 ? h`<h3>Closed profit over time, in dollars</h3>${line(d.curve.map(p => p.pnl), { label: 'Closed profit over time in dollars', x: i => at(d.curve[i].t) })}`
        : old ? '' : h`<h3>Closed profit over time, in dollars</h3>${none('The chart appears after two closed trades.')}`}
      <h3>Open paper positions</h3>${table(s.open_positions, [['Position', p => h`${side(p.side)} <b>${p.symbol}</b>`], ['Quantity', p => fmt(p.qty), 1],
        ['Entry', p => fmt(p.entry), 1], ['Current', p => p.last ? h`<b>${fmt(p.last)}</b>` : '--', 1], ['Stop', p => fmt(p.sl), 1],
        ['Target', p => fmt(p.tp), 1], ['Profit', p => sign(p.pnl), 1], ['Opened', p => ago(p.opened)], ['', p => btn('Close', 'close', p.id, 'danger')]], 'No open positions.')}`;
const cash0 = (x, money) => x == null ? '--' : money === 'USD' ? '$' + num(x) : `${num(x)} ${money || ''}`;
const symbols = () => WATCH.map(a => h`<option>${a.symbol}</option>`);
const plan = c => h`${fmt(c.entry)} / <span class="down">${fmt(c.stop)}</span> /
  <span class="up">${fmt(c.targets.at(-1))}</span>`;
const groups = (g, what) => table(Object.entries(g || {}), [[what, r => words(r[0])],
  ['Trades', r => r[1].trades, 1], ['Won', r => pct(r[1].win_rate), 1],
  ['Average', r => sign(r[1].expectancy_r, 2, 'R'), 1], ['Total', r => sign(r[1].total_r, 1, 'R'), 1]],
  'No closed trades yet.');
const range = c => c ? `${signed(c[0])}R to ${signed(c[1])}R` : '--';

function simResult(s) {
  if (!s) return '';
  const m = s.metrics;
  if (s.status !== 'ok') return h`<div class="note">Not enough data: ${s.warnings.join('; ')}</div>`;
  return h`<div class="tiles">${tile('target first', pct(m.first_touch.target, 1))}
    ${tile('stop first', pct(m.first_touch.stop, 1))}${tile('neither in time', pct(m.first_touch.neither, 1))}
    ${tile('needed to break even', pct(m.break_even_target_share, 1))}
    ${tile('average result', signed(m.expectancy_r, 3, 'R'))}</div>
    <div class="meta">${num(s.runs, 0)} runs, seed ${s.seed}, ${m.horizon_candles} candles ahead,
    ${m.days_of_history} days of history. A simulation, not a forecast.</div>
    ${s.warnings.map(w => h`<div class="note">${w}</div>`)}
    <details><summary>Assumptions</summary>${list(s.assumptions)}</details>`;
}

const targetNote = (t, mode) => !t ? '' : t.status !== 'ok' ? h`<div class="meta">Time Machine and the target: no choice, ${t.why}. The usual target stays.</div>`
  : h`<details><summary>Time Machine and the target: ${t.best === t.today ? h`keeps ${num(t.today)}R` : h`<b>${num(t.best)}R</b> instead of ${num(t.today)}R`}
    ${t.best === t.today ? '' : mode === 'auto' ? tag('used for automatic trades', 'info') : tag('report only', 'amber')}</summary>
    ${table(t.rows, [['Target', r => `${num(r.r)}R${r.r === t.today ? ' (usual)' : ''}${r.r === t.best ? ' ✔' : ''}`], ['Reached', r => pct(r.reached, 1), 1],
      ['Average result', r => sign(r.average, 3, 'R'), 1], ['Against the usual', r => sign(r.gain, 3, 'R'), 1]], '')}
    <p class="meta">${num(t.runs, 0)} futures built from ${t.days} days of past candles, ${t.candles} candles ahead, with the usual partial exits and the same stop.
      ${t.why}. A simulation, not a forecast.</p></details>`;
function ticket(o) {
  const i = o.intent || {}, z = o.size, p = o.plan, left = Math.max(0, Math.round(o.expires - Date.now() / 1000));
  const open = o.state === 'awaiting_approval';
  return h`<div class="card"><div class="row" style="margin-top:0">${side(p.side)} <b>${o.symbol}</b>
    ${state(o.state)} ${tag(o.adapter === 'paper' ? 'PAPER' : 'MT5', o.adapter === 'paper' ? 'info' : 'amber')}
    <span class="meta">${words(o.strategy)}, ${o.interval}, price from ${source(o.data_source)}</span>
    ${open ? h`<span class="meta">expires in ${left} s</span>` : ''}</div>
    ${o.reason ? h`<div class="note">${o.reason}</div>` : ''}
    ${kv({ Quantity: `${fmt(z.qty)} ${z.unit}`, 'Loss at the stop, costs in': `$${num(z.risk_amount)} (${num(z.risk_pct)}%)`,
      'Price now, costs in': fmt(p.entry), 'Accepted price range': i.price_low ? `${fmt(i.price_low)} to ${fmt(i.price_high)}` : '--',
      Stop: `${fmt(p.stop)} (${p.stop_rule})`, Target: fmt(p.target),
      'Position value': '$' + num(z.notional), 'Estimated costs': '$' + num(z.est_costs), 'Size limited by': z.limited_by })}
    <div class="meta">Takes ${pct(p.partial_fraction)} off at ${p.partial_at_r}R and moves the stop to the entry,
      ${pct(p.partial2_fraction)} of the rest at ${p.partial2_at_r}R, trails from ${p.trail_start_r}R.
      ${p.flat_by ? h` Closes before the market does, at ${at(p.flat_by)}.` : ''}
      ${o.adapter === 'mt5' ? h` <b class="gold">On MT5 only the stop and target are used; there are no partial exits.</b>` : ''}</div>
    <details><summary>Risk check: ${o.risk.verdict} (${o.risk.rules.filter(r => r.ok).length} of ${o.risk.rules.length} rules)</summary>
      ${list(o.risk.rules.map(r => `${r.ok ? '✔' : '✖'} ${r.rule}: ${r.detail ?? ''}`))}</details>
    ${o.target_check ? h`<div class="meta">${o.target_check.status !== 'ok' ? `Usual target kept: ${o.target_check.why}.`
      : o.target_check.changed ? `Target set by the Time Machine: ${num(o.target_check.best)}R, usually ${num(o.target_check.today)}R. The stop is not changed by it.`
      : `The Time Machine kept the usual target: ${o.target_check.why}.`}</div>` : ''}
    ${doubts(o)}
    ${open ? indiaNote(o.india) : ''}
    ${o.fingerprint ? h`<div class="meta">Fingerprint ${o.fingerprint.slice(0, 12)}. Any change to the order cancels this approval.</div>` : ''}
    <div class="row">${open ? [btn('✔ Approve this order', 'approve', o.id, 'primary'), btn('Decline', 'decline', o.id, 'danger')] : ''}
      ${btn('History', 'trace', o.trace_id)}</div></div>`;
}

/* ---------------- the sections ---------------- */
const cache = {};          /* orders by id, for approving exactly what was shown */
let sizeOut = '', picked = '', traceOut = '', issues = null, lab = '', frame = '';
const CHECK = { older_positive: 'older average not above 0', newest_positive: 'newest average not above 0', newest_range_above_zero: 'newest range reaches 0 or less',
  enough_newest_trades: 'too few new trades', significant_after_holm: 'could be luck', deflated_sharpe_ok: 'could be the luckiest of many' };

const weight = w => w === 'strong' ? tag('strong', 'bad') : w === 'weak' ? tag('weak', 'amber') : tag('note');
const objections = a => a.length ? h`<ul>${a.map(x => h`<li>${weight(x.weight)} <b>${x.about}</b>: ${x.text}</li>`)}</ul>` : h`<p>It found nothing against this trade.</p>`;
function doubts(o) { const k = o.skeptic; if (!k) return '';
  return h`<details open><summary>Reasons against this trade: ${k.strong} strong, ${k.weak} weak${k.refuses ? h` ${tag('the skeptic would refuse', 'amber')}` : ''}</summary>
      ${objections(k.objections)}
      ${o.skeptic_ai ? h`<p><b>AI comment</b> (it cannot refuse a trade): ${o.skeptic_ai.message}${o.skeptic_ai.comment && o.skeptic_ai.comment.severity != null
        ? ` Worry level ${o.skeptic_ai.comment.severity} of 10.` : ''}</p>` : ''}</details>
    ${k.evidence.length ? h`<details><summary>What each council member said</summary>${table(k.evidence, [['Member', e => h`${words(e.member)}<div class="meta">${e.kind}</div>`],
      ['Says', e => e.side || (e.score == null ? 'no answer' : 'unsure')], ['Strength', e => e.score == null ? '--' : num(Math.abs(e.score), 0), 1],
      ['Counts', e => e.votes ? num(e.weight, 1) : 'watch only', 1], ['For this trade', e => e.agrees == null ? '--' : e.agrees ? tag('for', 'good') : tag('against', 'bad')],
      ['Why', e => e.why]], '')}</details>` : ''}`; }
const graded = (name, t, does) => { const r = t.refused_trades, k = t.other_trades, enough = r.trades >= t.needed && k.trades >= t.needed;
  const row = (l, m) => ({ l, m }), ci = m => m.expectancy_ci95 ? `${signed(m.expectancy_ci95[0])} to ${signed(m.expectancy_ci95[1])}` : '--';
  return h`<h3>${name}</h3><p>${does} It has looked at ${t.checked} trade${t.checked === 1 ? '' : 's'} and objected to ${t.objected}.</p>
    ${table([row('It objected', r), row('It did not object', k)], [['Closed trades', x => x.l], ['Trades', x => x.m.trades, 1],
      ['Won', x => x.m.trades ? pct(x.m.win_rate) : '--', 1], ['Average result', x => x.m.trades ? h`${sign(x.m.expectancy_r, 2, 'R')}` : '--', 1], ['95% range', x => ci(x.m), 1]], '')}
    <p>${enough ? 'If the trades it objected to did clearly worse, it is worth switching on.'
      : `Too early to judge: it needs ${t.needed} closed trades in each row.`}</p>`; };

const folio = (name, a, limit) => { const e = a.exposure, y = a.stress.past_year, m = r => h`<span class="${r.pnl < 0 ? 'down' : ''}">${usd(r.pnl)}</span>`;
  const net = [['Net', r => signed(r.net_pct, 1, '%'), 1]];
  return h`<h3>${name === 'mt5' ? 'MT5 demo' : 'Paper'} trades as one portfolio</h3>
    ${a.waiting.length ? h`<div class="note">Still getting daily prices for ${a.waiting.join(', ')}.</div>` : ''}
    <div class="tiles">${tile('open trades', a.trades)}${tile('pairs that are really one bet', a.alike)}
      ${tile('if every stop is hit', usd(a.stress.stops.pnl))}
      ${tile('worst day of the past year', y.worst_day == null ? '--' : h`${usd(y.worst_day)} (${signed(y.worst_day_pct, 1, '%')})`)}</div>
    ${a.trades ? h`<details open><summary>Stress test: sudden bad moves</summary><p>Stops are ignored here, because prices can jump over them.
        The moves are examples, not forecasts.</p>${table(a.stress.moves, [['What happens', r => r.name], ['Loss', m, 1], ['Of capital', r => signed(r.pct, 1, '%'), 1]],
          'None of the example moves would lose money.')}
        ${y.worst_day == null ? '' : h`<p>Replaying the last ${y.days} days with these trades: the worst day was ${new Date(y.worst_date * 1000).toLocaleDateString()},
          and 1 day in 20 was ${usd(y.bad_day)} or worse.${y.left_out.length ? ` Left out, no daily prices: ${y.left_out.join(', ')}.` : ''}</p>`}</details>
      <details open><summary>How alike the open trades are</summary>${table(a.pairs, [['First', r => h`${side(r.a_side)} <b>${r.a}</b>`],
        ['Second', r => h`${side(r.b_side)} <b>${r.b}</b>`], ['Alike', r => r.same_bet == null ? '--' : pct(r.same_bet), 1],
        ['', r => r.same_bet == null ? tag('unknown', 'amber') : r.same_bet >= limit ? tag('one bet', 'bad') : r.same_bet <= -limit ? tag('opposite bets', 'info') : tag('ok', 'good')]],
        'Needs two open trades.')}</details>
      <details><summary>Where the money is</summary>
        ${table(e.groups, [['Group', r => r.name], ['Trades', r => r.trades, 1], ['Bought', r => '$' + num(r.bought), 1], ['Sold', r => '$' + num(r.sold), 1], ...net], '')}
        ${table(e.currencies, [['Currency', r => r.name], ...net], 'No currency trades are open.')}</details>` : ''}`; };
const S = {
  scanner: { name: 'Market Scanner', every: 5000,
    top: () => h`<h2>Market Scanner</h2><p>Checks the selected markets for 13 kinds of setup, on completed
      candles only. A scan never places a trade.</p><div class="row">${btn('Scan now', 'scan', '', 'primary')}</div>`,
    load: async () => [await api('overview'), await (await fetch('/api/market')).json(), await api('candidates')],
    view: ([o, m, c]) => { const n = {}; c.candidates.filter(x => ['potential', 'confirmed'].includes(x.status))
        .forEach(x => { n[x.symbol] = (n[x.symbol] || 0) + 1; });
      return h`${regions()}${region === 'in' ? indiaMarket(c.india) : ''}<div class="tiles">${tile('last scan', o.scan.running ? 'running' : ago(o.scan.ts))}
        ${tile('markets checked', o.scan.checked)}${tile('new setups', o.scan.found)}
        ${tile('waiting', o.candidates.potential)}${tile('confirmed', o.candidates.confirmed)}</div>
      ${Object.keys(o.scan.skipped || {}).length ? h`<details><summary>Skipped markets
        (${Object.values(o.scan.skipped).reduce((x, y) => x + y, 0)})</summary>${list(Object.entries(o.scan.skipped).map(([k, v]) => `${k}: ${v}`))}</details>` : ''}
      ${table((m.market || []).filter(x => !x.unselected && inRegion(x.symbol)), [['Market', x => h`<b>${x.symbol}</b> <span class="meta">${x.type}</span>`],
        ['Price', x => fmt(x.price), 1], ['Change, 60 candles', x => sign(x.change_pct, 2, '%'), 1],
        ['Source', x => source(x.source)], ['Updated', x => ago(x.ts)],
        ['Market', x => x.market_open == null ? '--' : x.market_open ? tag('open', 'good') : tag('closed')],
        ['Active setups', x => n[x.symbol] || 0, 1], ['', x => btn('Chart', 'chart', x.symbol)]],
        'No market data yet. The engine fills this in within a minute of starting.')}`; } },

  candidates: { name: 'Trade Candidates', every: 5000,
    top: () => h`<h2>Trade Candidates</h2><p>The setup score ranks setups against each other. It is not the
      chance of winning. Only confirmed setups can become an order.</p>`,
    load: () => api('candidates'),
    view: d => h`${regions()}${table(d.candidates.filter(c => inRegion(c.symbol)), [['Market', c => h`${side(c.direction)} <b>${c.symbol}</b> <span class="meta">${c.interval}</span> ${indiaTag(c.india)}`],
      ['Setup', c => h`${words(c.strategy)}<div class="meta">${(c.reasons || []).slice(0, 2).join('; ')}</div>`],
      ['Score', c => num(c.setup_score, 0), 1], ['Entry / stop / target', plan], ['State', c => state(c.status)],
      ['Source', c => source(c.data_source)], ['Found', c => ago(c.detected_at)],
      ['', c => c.status === 'confirmed' ? btn('Prepare order', 'ticket', c.id, 'primary') : btn('History', 'trace', c.trace_id)]],
      nothing('No setups found yet'))}` },

  entry: { name: 'Entry Monitor', every: 5000,
    top: () => h`<h2>Entry Monitor</h2><p>A setup is confirmed when the next completed candle holds the level and
      no check fails. It expires after four candles.</p>`,
    load: () => api('candidates'),
    view: d => { const a = d.candidates.filter(c => ['potential', 'confirmed'].includes(c.status) && inRegion(c.symbol));
      return h`${regions()}${a.length ? a.map(c => h`<div class="card">${side(c.direction)} <b>${c.symbol}</b> ${words(c.strategy)}
        ${state(c.status)} <span class="meta">price ${fmt(c.price_now)}, level ${fmt(c.level)}, expires ${at(c.expires_at)}</span>
        <p>${c.entry_state ? c.entry_state.reason : 'waiting for the next check'}</p>
        ${c.entry_state ? list(c.entry_state.checks.map(k => `${k.ok == null ? '–' : k.ok ? '✔' : '✖'} ${k.check}: ${k.detail}`)) : ''}
        ${indiaNote(c.india)}${targetNote(c.target_check, d.targets)}
        ${c.status === 'confirmed' ? btn('Prepare order', 'ticket', c.id, 'primary') : ''}</div>`)
        : none(nothing('No active setups'))}`; } },

  exit: { name: 'Exit Planner', every: 5000,
    top: () => h`<h2>Exit Planner</h2><p>Leave the fields empty to use the setup's own plan. Preparing an order
      does not place it.</p><div class="row">
      <label>Confirmed setup<select id="x-c" style="width:240px"></select></label>
      <label>Stop rule<select id="x-r"><option value="">from the setup</option><option value="atr">ATR multiple</option>
        <option value="percent">percent</option><option value="price">exact price</option></select></label>
      <label>Stop value<input id="x-v" type="number" step="any" min="0"></label>
      <label>Target in R<input id="x-t" type="number" step="0.1" min="0.5"></label>
      <label>Time limit, minutes<input id="x-m" type="number" min="1"></label>
      <label>Send to<select id="x-a"><option value="paper">paper</option>
        <option value="mt5">MT5 demo</option></select></label>
      ${btn('Prepare order', 'exitplan', '', 'primary')}</div>`,
    load: async () => [await api('candidates'), await (await fetch('/api/status')).json()],
    view: ([d, s]) => { const el = $('x-c'), ok = d.candidates.filter(c => c.status === 'confirmed' && inRegion(c.symbol));
      if (el && document.activeElement !== el) { const was = el.value;
        el.innerHTML = put(ok.length ? ok.map(c => h`<option value="${c.id}">${c.symbol} ${c.direction} ${words(c.strategy)}</option>`)
          : h`<option value="">none confirmed</option>`); if (ok.some(c => c.id === was)) el.value = was; }
      const now = el && ok.find(c => c.id === el.value), auto = s.auto_account === 'mt5';
      const pick = auto && $('x-a') && $('x-a').querySelector('[value=paper]'); if (pick) pick.remove();
      return h`${regions()}${now ? h`${indiaNote(now.india)}${targetNote(now.target_check, d.targets)}` : ''}
        ${auto ? h`<h3>Open MT5 positions and their exits</h3>${table(s.main.positions, [['Position', p => h`${side(p.side)} <b>${p.symbol}</b>`],
          ['Entry', p => fmt(p.entry), 1], ['Stop now', p => fmt(p.sl), 1], ['Target', p => fmt(p.tp), 1], ['Left', p => fmt(p.qty), 1], ['Profit', p => sign(p.pnl), 1],
          ['Stop at entry', p => p.be_moved ? 'yes' : 'no'], ['Followed by', p => p.auto ? 'Chronos' : 'stop and target only'],
          ['', p => p.order_id ? btn('Close', 'closemt5', p.order_id, 'danger') : '']], 'No open MT5 positions.')}` : ''}
        ${auto && !s.open_positions.length ? '' : h`<h3>Open paper positions and their exits</h3>${table(s.open_positions, [
        ['Position', p => h`${side(p.side)} <b>${p.symbol}</b>`], ['Entry', p => fmt(p.entry), 1],
        ['Stop now', p => fmt(p.sl), 1], ['Target', p => fmt(p.tp), 1], ['Left', p => fmt(p.qty), 1],
        ['Profit', p => sign(p.pnl), 1], ['Stop at entry', p => p.be_moved ? 'yes' : 'no'],
        ['Closes by', p => p.plan && p.plan.flat_by ? at(p.plan.flat_by) : '--'],
        ['', p => btn('Close', 'close', p.id, 'danger')]], 'No open positions.')}`}`; } },

  time: { name: 'Time Machine', every: 2500,
    top: () => h`<h2>Time Machine</h2><p>Replays the scanner and the live exit rules on past candles with costs,
      then checks them on data the choice did not see. Past results do not promise future ones.</p>
      <div class="row"><label>Market<select id="t-s">${symbols()}</select></label>
      <label>Timeframe<select id="t-i"><option>5m</option><option selected>15m</option><option>30m</option><option>1h</option><option>1d</option><option value="1w">1 week</option></select></label>
      <label>Candles<input id="t-b" type="number" value="2500" min="500" max="5000"></label>
      <label>Runs<input id="t-n" type="number" value="10000" min="1000" max="50000"></label>
      <label>Seed<input id="t-seed" type="number" value="1" min="0"></label>
      <label>Risk per trade %<input id="t-r" type="number" value="1" step="0.1" min="0.1" max="5"></label>
      <label>Missed winners %<input id="t-miss" type="number" value="0" min="0" max="90"></label>
      <label>Extra cost, R<input id="t-x" type="number" value="0" step="0.05" min="0" max="1"></label>
      ${btn('Run study', 'study', '', 'primary')}</div>
      <div class="row"><label>Or simulate one active setup<select id="t-c" style="width:240px"></select></label>
      ${btn('Simulate setup', 'simulate')}</div><div id="t-sim"></div>`,
    load: async () => [await api('study'), await api('candidates')],
    view: ([d, c]) => { const el = $('t-c'), a = c.candidates.filter(x => ['potential', 'confirmed'].includes(x.status));
      if (el && document.activeElement !== el) { const was = el.value;
        el.innerHTML = put(a.length ? a.map(x => h`<option value="${x.id}">${x.symbol} ${x.direction} ${words(x.strategy)}</option>`)
          : h`<option value="">no active setups</option>`); if (a.some(x => x.id === was)) el.value = was; }
      const run = d.running ? h`<div class="note">A study is running. It usually takes under a minute.</div>` : '';
      if (d.error) return h`<div class="note">The study failed: ${d.error}</div>`;
      if (!d.result) return h`${run}${d.running ? '' : none('No study has been run yet.')}`;
      const r = d.result, m = r.replay.metrics, w = r.walk_forward, k = r.monte_carlo, km = k.metrics;
      return h`${run}<h3>${r.symbol} ${r.interval}, ${source(r.source)}, ${m.candles || 0} candles, run ${ago(r.ts)}</h3>
      ${m.start ? h`<div class="meta">${at(m.start)} to ${at(m.end)}</div>` : ''}
      ${m.trades ? h`<div class="tiles">${tile('trades', m.trades)}${tile('won', pct(m.win_rate))}
        ${tile('average result', signed(m.expectancy_r, 2, 'R'))}${tile('95% range of the average', range(m.expectancy_ci95))}
        ${tile('profit factor', num(m.profit_factor))}${tile('deepest drop', num(m.max_drawdown_r, 1) + 'R')}
        ${tile('losses in a row', m.max_consecutive_losses)}</div>` : ''}
      ${r.replay.warnings.map(x => h`<div class="note">${x}</div>`)}
      ${m.curve ? h`<h3>Running total after costs, in R, by trade</h3>${line(m.curve, { unit: 'R', label: 'Running total of replayed trades in R', x: i => 'trade ' + (i + 1) })}
        <h3>By strategy</h3>${groups(m.by_strategy, 'Strategy')}<h3>By market condition</h3>${groups(m.by_regime, 'Condition')}` : ''}
      <h3>Walk-forward: strategies picked on the past, judged on what came next</h3>
      ${w.warnings.map(x => h`<div class="note">${x}</div>`)}
      ${table(w.metrics.folds || [], [['Test period', f => `${at(f.test_from)} to ${at(f.test_to)}`],
        ['Chosen', f => f.chosen.map(words).join(', ') || 'none was positive'], ['Before', f => sign(f.train_expectancy_r, 2, 'R'), 1],
        ['After', f => sign(f.test_expectancy_r, 2, 'R'), 1], ['Trades', f => f.test_trades, 1]], 'Not run.')}
      <h3>Same trades in ${num(k.runs, 0)} random orders</h3>
      ${k.warnings.map(x => h`<div class="note">${x}</div>`)}
      ${k.status === 'ok' ? h`${line(km.bands.map(b => b.p50), { band: km.bands.map(b => [b.p5, b.p95]), unit: '%',
        label: 'Middle result and 90% band of the simulated account', x: i => 'trade ' + Math.round(1 + i * (km.trades_per_run - 1) / (km.bands.length - 1)) })}
        <div class="meta">Line: middle run. Shaded: 90% of runs. Seed ${k.seed}, ${km.risk_pct}% risked per trade.</div>
        ${table(['return_pct', 'max_drawdown_pct', 'max_consecutive_losses'], [['Result', x => ({ return_pct: 'Return %',
          max_drawdown_pct: 'Deepest drop %', max_consecutive_losses: 'Losses in a row' })[x]],
          ...[5, 25, 50, 75, 95].map(q => [q + '%', x => num(km[x]['p' + q], x.startsWith('max_c') ? 0 : 1), 1])], '')}
        <p>${pct(km.share_of_runs_ending_down, 1)} of runs ended lower than they started.
        ${pct(km.share_of_runs_drawdown_over_20pct, 1)} fell more than 20% at some point.</p>` : ''}
      <details><summary>Assumptions</summary>${list([...r.replay.assumptions, ...k.assumptions])}</details>`; } },

  risk: { name: 'Risk Dashboard', every: 5000,
    top: () => h`<h2>Risk Dashboard</h2><p>These limits are checked by code before every order, and again when it is
      sent. No AI opinion can override a block. Change them in .env.</p>`,
    load: () => api('risk'),
    view: d => h`${d.killed ? h`<div class="note">Trading is halted: ${d.killed}</div>` : ''}
      <div class="tiles">${tile('capital used for sizing', '$' + num(d.capital))}${tile('equity', '$' + num(d.equity))}
        ${tile('risk per trade', num(d.risk_per_trade_pct, 1) + '%')}</div>
      ${table(d.usage, [['Limit', u => u.name], ['Used', u => `${num(u.used, u.unit ? 2 : 0)}${u.unit} of ${u.limit}${u.unit}`, 1],
        ['', u => { const p = Math.min(100, 100 * u.used / u.limit); return h`<div class="meter"><i
          class="${p >= 100 ? 'bad' : p >= 70 ? 'amber' : ''}" style="width:${p}%"></i></div>`; }],
        ['', u => u.used >= u.limit ? tag('reached', 'bad') : u.used >= 0.7 * u.limit ? tag('close', 'amber') : tag('ok', 'good')]], '')}
      <div class="row">${btn('Reset losing streak', 'streak')}</div>
      <h3>Currency lean of open positions</h3>${Object.keys(d.currency_lean).length
        ? list(Object.entries(d.currency_lean).map(([k, v]) => `${k}: ${v > 0 ? 'net bought' : 'net sold'} (${Math.abs(v)})`)) : none('None.')}
      <h3>Waiting after a loss</h3>${Object.keys(d.cooldowns).length
        ? list(Object.entries(d.cooldowns).map(([k, v]) => `${k} until ${at(v)}`)) : none('None.')}
      <h3>Recently blocked</h3>${table(d.blocked, [['When', b => ago(b.ts)], ['Market', b => b.symbol], ['Why', b => b.reason]], 'Nothing blocked.')}` },

  together: { name: 'Portfolio Intelligence', every: 10000,
    top: () => h`<h2>Portfolio Intelligence</h2><p>Your open trades looked at as one: which are really the same bet, and what
      a sudden bad move would cost.</p>`,
    load: () => api('portfolio'),
    view: f => h`${Object.entries(f.accounts).map(([k, a]) => folio(k, a, f.limit))}
      <h3>Similar-trades check: ${{ report: 'reporting only', block: 'on', off: 'off' }[f.mode]}</h3><p>${f.mode === 'block'
        ? `A new trade is refused when it is ${pct(f.limit)} or more alike with an open one.` : f.mode === 'report'
        ? `It blocks nothing. It writes down which trades it would have refused at ${pct(f.limit)} alike or more.`
        : 'It does not look at new trades.'} ${f.tickets_checked ? `Of the last ${f.tickets_checked} trades checked, it would have refused ${f.would_block}.` : ''}</p>
      ${table(f.notes, [['When', n => ago(n.ts)], ['Trade', n => h`${side(n.side)} <b>${n.symbol}</b>`], ['Result', n => n.message]], 'No trades checked yet.')}` },

  research: { name: 'Research Lab', every: 0,
    top: () => h`<h2>Research Lab</h2><p>Studies replay every setup on old prices, costs included. A setup must pass all six
      checks before it is worth trusting. Past results do not promise future ones.</p>`,
    load: async () => { const l = await api('research'), id = lab || (l.studies[0] || {}).id;
      return [l, id ? await api('research/' + encodeURIComponent(id)) : null]; },
    view: ([l, d]) => h`<h3>Saved studies</h3>${table(l.studies, [['Study', s => h`<b>${s.name || s.id}</b><div class="meta">${at(s.created)}, code ${s.code_version}</div>`],
        ['Markets', s => s.markets, 1], ['Trades', s => num(s.trades, 0), 1], ['Result', s => s.verdict],
        ['Repeat', s => !s.rerun_of ? 'first run' : s.repeat_matches == null ? 'original not here' : s.repeat_matches ? tag('same result', 'good') : tag('different result', 'bad')],
        ['', s => d && s.id === d.id ? tag('shown below', 'info') : btn('Show', 'study1', s.id)]],
        'No studies yet. Run one with the command below.')}
      ${!d ? '' : h`<h3>${d.name || d.id}: ${d.verdict}</h3>
      ${d.same_rules_now ? '' : h`<div class="note">The setup rules have changed since this study, so today's setups may behave differently.</div>`}
      <div class="tiles">${Object.entries(d.by_interval).map(([iv, m]) => [tile(`trades on ${iv}`, num(m.trades, 0)), tile('won', pct(m.win_rate, 1)),
        tile('average result', signed(m.expectancy_r, 3, 'R')), tile('95% range', range(m.expectancy_ci95)), tile('usual cost', m.avg_cost_r == null ? '--' : num(m.avg_cost_r, 3) + 'R'),
        tile('deepest drop', num(m.max_drawdown_r, 0) + 'R')])}</div>
      ${d.curve.length > 1 ? h`<h3>All simulated trades added up, in R</h3>${line(d.curve.map(p => p.r), { unit: 'R', label: 'Sum of all simulated trades in R', x: i => new Date(d.curve[i].t * 1000).toLocaleDateString() })}
        <p class="meta">Many of these trades overlap, so one account could not have taken them all.</p>` : h`<p class="meta">The list of single trades is not on this PC, so there is no chart.</p>`}
      <h3>Every setup</h3><p>Older is the first ${pct(d.pass_marks.older_share)} of the time, newest is the rest. A real edge should show in both.</p>
      ${table(d.setups, [['Setup', x => h`<b>${words(x.strategy)}</b> ${x.interval}`], ['Trades', x => num(x.trades, 0), 1], ['Older', x => sign(x.older.expectancy_r, 3, 'R'), 1],
        ['Newest', x => sign(x.newest.expectancy_r, 3, 'R'), 1], ['95% range, newest', x => range(x.newest_ci95_days), 1],
        ['Checks passed', x => { const k = Object.values(x.checks); return `${k.filter(Boolean).length} of ${k.length}`; }, 1], ['', x => x.passes ? tag('passed', 'good') : tag('failed', 'bad')],
        ['Failed on', x => Object.entries(x.checks).filter(c => !c[1]).map(c => CHECK[c[0]] || words(c[0])).join(', ') || '--']], 'No setup made a trade.')}
      <details><summary>How it was done</summary>${kv({ 'Prices from': `${new Date(d.from * 1000).toLocaleDateString()} to ${new Date(d.to * 1000).toLocaleDateString()}`,
          'Random seed': d.seed, 'Rules version': d.rules_hash, 'Study id': d.id, 'Took': d.seconds == null ? '--' : num(d.seconds / 60, 0) + ' min' })}${list(d.assumptions)}
        <p>The markets were chosen today. Markets that failed or were removed in the past are not in the study, which can make results look better than they were.</p></details>
      <details><summary>Prices used (${d.data.length})</summary>${table(d.data, [['Market', x => h`<b>${x.symbol}</b> ${x.interval}`], ['Source', x => source(x.source)], ['Candles', x => num(x.candles, 0), 1],
        ['First', x => at(x.start)], ['Last', x => at(x.end)], ['Cost, there and back', x => num(x.costs.round_trip_bp / 100, 2) + '%', 1]], '')}</details>`}
      <h3>Run a new study</h3><p>A study can take 20 minutes and a lot of memory, so it runs in its own window, not here:</p>
      <p><code>.venv\\Scripts\\python.exe -m chronos_trader.core.research study --intervals 1h</code></p>` },

  size: { name: 'Position Sizing', every: 0,
    top: () => h`<h2>Position Sizing</h2><p>A calculator. It shows the size the engine would use and what the risk
      check would say. It places nothing.</p><div class="row"><label>Market<select id="z-s">${symbols()}</select></label>
      <label>Side<select id="z-d"><option>BUY</option><option>SELL</option></select></label>
      <label>Entry<input id="z-e" type="number" step="any" min="0"></label>
      <label>Stop<input id="z-l" type="number" step="any" min="0"></label>
      <label>Target (optional)<input id="z-t" type="number" step="any" min="0"></label>
      <label>Risk % (optional)<input id="z-r" type="number" step="0.1" min="0" max="5"></label>
      ${btn('Calculate', 'size', '', 'primary')}</div>`,
    load: async () => null, view: () => sizeOut || none('Enter an entry and a stop.') },

  approval: { name: 'Order Approval', every: 1000,
    top: () => h`<h2>Order Approval</h2><p>Nothing here is placed until you approve it. The price, data and every risk
      rule are checked again when you do.</p>`,
    load: () => api('orders'),
    view: d => { d.orders.forEach(o => { cache[o.id] = o; });
      const w = d.orders.filter(o => o.state === 'awaiting_approval');
      const p = picked && !w.some(o => o.id === picked) && d.orders.find(o => o.id === picked);
      return h`${w.map(ticket)}${p ? ticket(p) : ''}${w.length || p ? '' : none('No orders are waiting. Prepare one from a confirmed setup.')}`; } },

  execution: { name: 'Execution Monitor', every: 5000,
    top: () => h`<h2>Execution Monitor</h2><p>Every order, where it went and what came back.</p>
      <div class="row">${btn('Compare with positions', 'reconcile')}</div>`,
    load: async () => [await api('orders'), await api('overview')],
    view: ([d, o]) => h`${issues ? issues.length ? h`<div class="note">${list(issues.map(x => typeof x === 'string' ? x : x.issue || x.message || JSON.stringify(x)))}</div>`
        : h`<p>Orders and positions agree.</p>` : ''}
      ${table(d.orders.filter(x => x.adapter === 'mt5' || o.safety.auto_account !== 'mt5'), [['Updated', x => ago(x.updated)], ['Order', x => h`${side(x.plan.side)} <b>${x.symbol}</b>`],
        ['Where', x => x.adapter], ['State', x => state(x.state)], ['Quantity', x => fmt((x.result || {}).fill_qty ?? x.size.qty), 1],
        ['Asked', x => fmt(x.plan.entry), 1], ['Filled', x => fmt((x.result || {}).fill_price), 1], ['Note', x => (x.result || {}).error || x.reason],
        ['', x => h`${btn('History', 'trace', x.trace_id)} ${x.adapter === 'mt5' && x.state === 'filled' ? btn('Close', 'closemt5', x.id, 'danger') : ''}`]],
        'No orders yet.')}
      <h3>MT5 bridge</h3><p>${!o.safety.mt5_enabled ? 'Off. Set MT5_ENABLED=true in .env to use it.'
        : o.mt5.ready ? `Ready, ${o.mt5.demo ? 'demo' : 'REAL'} account, last report ${ago(o.mt5.last_report)}.` : o.mt5.why}</p>
      ${o.mt5.positions.length ? table(o.mt5.positions, [['Position', p => h`${side(p.side)} ${p.symbol}`], ['Quantity', p => fmt(p.qty), 1],
        ['Entry', p => fmt(p.entry), 1], ['Stop', p => fmt(p.sl), 1], ['Target', p => fmt(p.tp), 1], ['Profit', p => sign(p.pnl), 1]], '') : ''}
      ${mt5Results(o.mt5.results, o.mt5.currency)}` },

  alerts: { name: 'Intelligent Alerts', every: 5000,
    top: () => h`<h2>Intelligent Alerts</h2><p>Each event rings once. A price alert is removed after it rings.</p>
      <div class="row"><label>Market<select id="a-s">${symbols()}</select></label>
      <label>When price is<select id="a-k"><option>above</option><option>below</option></select></label>
      <label>Level<input id="a-l" type="number" step="any" min="0"></label>${btn('Add price alert', 'rule', '', 'primary')}
      ${btn('Mark all read', 'ack')}</div>`,
    load: () => api('alerts'),
    view: d => h`${d.rules.length ? h`<h3>Price alerts waiting</h3>${table(d.rules, [['Market', r => r.symbol], ['When', r => r.kind],
        ['Level', r => fmt(r.level), 1], ['', r => btn('Remove', 'unrule', r.id)]], '')}` : ''}
      ${table(d.alerts, [['When', a => ago(a.ts)], ['Kind', a => tag(words(a.kind), a.severity === 'warn' ? 'amber' : a.severity === 'info' ? 'info' : 'bad')],
        ['Market', a => a.symbol], ['Message', a => a.message], ['', a => a.acked ? '' : tag('new', 'amber')]], 'No alerts yet.')}` },

  strategies: { name: 'Strategy Analytics', every: 10000,
    top: () => h`<h2>Strategy Analytics</h2><p>Closed automatic trades, after costs. R is the result
      divided by the amount first risked.</p>`,
    load: async () => { const all = await api('analytics'), iv = frame || all.bot_interval;
      return !iv || iv === 'all' ? all : api('analytics?interval=' + encodeURIComponent(iv)); },
    view: d => h`${d.by_interval ? h`<h3>Progress of the ${d.account === 'mt5' ? 'MT5 demo' : 'paper'} run</h3><p>Each timeframe is a test of its own, so its trades are counted separately.
        Chronos now trades on ${d.bot_interval}.</p>
      ${table(Object.entries({ [d.bot_interval]: { trades: 0, won: 0, pnl: 0 }, ...d.by_interval }), [['Timeframe', r => h`<b>${r[0]}</b> ${r[0] === d.bot_interval ? tag('now', 'info') : ''}`],
        ['Closed trades', r => `${r[1].trades} of ${d.min_trades}`, 1], ['', r => h`<div class="meter"><i style="width:${Math.min(100, 100 * r[1].trades / d.min_trades)}%"></i></div>`],
        ['Won', r => r[1].won, 1], ['Profit', r => usd(r[1].pnl), 1], ['', r => r[0] === d.interval ? tag('shown below', 'info') : btn('Show', 'frame', r[0])]], '')}
      <div class="row">${d.interval ? btn('Show all together', 'frame', 'all') : ''}</div>
      <h3>${d.interval ? `Results on ${d.interval}` : 'Results of all timeframes together'}</h3>` : ''}
      ${d.overall.trades ? h`${d.overall.trades < d.min_trades ? h`<div class="note">Only ${d.overall.trades}
        trades. With fewer than ${d.min_trades}, these averages are mostly chance.</div>` : ''}
      <div class="tiles">${tile('trades', d.overall.trades)}${tile('won', pct(d.overall.win_rate))}
        ${tile('average result', signed(d.overall.expectancy_r, 2, 'R'))}${tile('95% range of the average', range(d.overall.expectancy_ci95))}
        ${tile('profit factor', num(d.overall.profit_factor))}</div>` : ''}
      ${d.setups && d.setups.length ? h`<h3>Is a setup getting worse${d.bot_interval ? ` on ${d.interval || d.bot_interval}` : ''}?</h3><p>This only warns you. It never switches a setup off.</p>
        ${table(d.setups, [['Setup', s => words(s.strategy)], ['Trades', s => s.trades, 1], ['Average result', s => sign(s.average_r, 2, 'R'), 1],
          ['', s => tag(s.state, { ok: 'good', 'too few': 'amber' }[s.state] || 'bad')], ['Why', s => s.why]], '')}` : ''}
      <h3>By strategy</h3>${groups(d.by_strategy, 'Strategy')}<h3>By market condition</h3>${groups(d.by_regime, 'Condition')}
      <h3>By where the idea came from</h3>${groups(d.by_source, 'Source')}` },

  council: { name: 'AI Council Intelligence', every: 15000,
    top: () => h`<h2>AI Council Intelligence</h2><p>Every member's forecast is written down first and marked right or
      wrong six candles later. A lower Brier score is better; 0.25 is a coin flip.</p>`,
    load: () => api('intelligence'),
    view: d => { const c = d.champion; return h`<div class="tiles">${tile('forecasts marked', d.resolved)}${tile('waiting', d.waiting)}</div>
      ${table(Object.entries(d.models), [['Member', r => words(r[0])], ['Forecasts', r => r[1].n, 1],
        ['Right', r => pct(r[1].accuracy, 1), 1], ['95% range', r => r[1].accuracy_ci95.map(x => pct(x)).join(' to '), 1],
        ['Brier', r => num(r[1].brier, 3), 1], ['Better than base rate', r => r[1].skill == null ? '--' : signed(100 * r[1].skill, 1, '%'), 1],
        ['Calibration error', r => pct(r[1].calibration_error, 1), 1],
        ['', r => !r[1].enough_data ? tag('too few', 'amber') : r[1].drift && r[1].drift.worse ? tag('getting worse', 'bad') : tag('ok', 'good')],
        ['Change', r => r[1].drift && r[1].drift.now != null ? `${num(r[1].drift.before, 3)} to ${num(r[1].drift.now, 3)}` : 'too early', 1]],
        'No forecasts have been marked yet.')}
      ${Object.entries(d.models).filter(r => r[1].enough_data).map(r => h`<details><summary>Calibration of ${words(r[0])}</summary>
        ${table(r[1].calibration, [['Said "up"', b => pct(b.said), 1], ['Went up', b => pct(b.happened), 1], ['Times', b => b.n, 1]], '')}</details>`)}
      <h3>When members agree</h3>${table(Object.entries(d.agreement), [['Votes', r => r[0] === 'strong' ? '80% or more agree' : 'split'],
        ['Forecasts', r => r[1].n, 1], ['Council right', r => pct(r[1].accuracy, 1), 1]], '')}
      <h3>Champion and challenger</h3><p>The challenger learns from new candles. The champion votes and only changes if you
        promote the challenger, which needs ${c.needed} shared forecasts and a clear gain.</p>
      <p>${c.why}${c.ci95 ? `. Brier gain ${c.improvement} (95% range ${c.ci95[0]} to ${c.ci95[1]})` : ''}</p>
      ${c.can_promote ? btn('Promote challenger', 'promote', '', 'primary') : ''}
      ${d.rollback && d.rollback.promoted_at ? h`<h3>Undo the last promotion</h3><p>The challenger was promoted ${ago(d.rollback.promoted_at)}. The old model
        still makes forecasts without voting, to show whether the change helped.</p>
        <p>${d.rollback.gain == null ? `${d.rollback.n} shared forecasts so far; ${d.min_n} are needed to compare.`
          : d.rollback.z >= 2 ? 'The new model does better than the old one.' : d.rollback.z <= -2 ? h`${tag('worse', 'bad')} The old model does better than the new one.`
          : 'There is no clear difference yet.'}</p>
        ${d.rollback.possible ? btn('Bring back the old model', 'rollback', '', 'danger') : h`<div class="note">${d.rollback.why}</div>`}` : ''}
      ${d.inputs ? h`<h3>Has the market changed?</h3><p>${d.inputs.shifted.length ? `${d.inputs.shifted.length} of ${d.inputs.checked} inputs of the model look
        different from before: ${d.inputs.shifted.slice(0, 6).map(x => words(x.input)).join(', ')}. The model may know less about a market like this.`
        : `The ${d.inputs.checked} inputs of the model look the same as before.`}</p>` : h`<p class="meta">"Change" compares the newest forecasts with older ones. It needs 200 forecasts spread over enough separate hours.</p>`}`; } },

  skeptic: { name: 'Skeptic', every: 10000,
    top: () => h`<h2>Skeptic</h2><p>It looks for reasons not to take a trade. It uses fixed rules, never says a trade is good,
      and can never undo a risk block. One strong reason or three weak ones make it object.</p>`,
    load: () => api('skeptic'),
    view: d => h`${graded('Is the skeptic right?', d.skeptic, { report: 'It is only reporting: it stops nothing.', veto: 'It is on: it stops automatic trades. Your own trades are never stopped.', off: 'It is off.' }[d.mode])}
      ${graded('Is the similar-trades check right?', d.similar, 'This one looks for trades that repeat an open one. See Portfolio Intelligence.')}
      <h3>Latest trades it looked at</h3>${d.recent.length ? d.recent.map(n => h`<div class="card">${side(n.side)} <b>${n.symbol}</b>
        ${n.refuses ? tag('objects', 'amber') : tag('no objection', 'good')} <span class="meta">${n.source === 'auto' ? 'automatic' : 'yours'}, ${ago(n.ts)}</span>
        ${objections(n.objections)}${btn('History', 'trace', n.trace_id)}</div>`) : none('It has not looked at any trades yet.')}` },

  news: { name: 'News & Events', every: 30000,
    top: () => h`<h2>News & Events</h2><p>Headlines about the same event are joined into one story. Chronos stops new trades
      close to a big event for that market. The story score is only being tested; it does not vote.</p>`,
    load: () => api('news'),
    view: d => { const c = d.counts, few = a => a.length > 6 ? `${a.slice(0, 6).join(', ')} and ${a.length - 6} more` : a.join(', ');
      const web = u => /^https?:\/\//.test(u || '');
      return h`${d.calendar.ok ? '' : h`<div class="note">The economic calendar is ${d.calendar.fetched ? `from ${ago(d.calendar.fetched)}` : 'missing'}${d.calendar.error ? ` (${d.calendar.error})` : ''}.
        Chronos may not stop trades before big news. Check the news yourself.</div>`}
      ${d.india.mode !== 'off' && d.india.ends_soon ? h`<div class="note">The list of India dates ends on ${new Date(d.india.until * 1000).toLocaleDateString()} and needs new dates.</div>` : ''}
      <div class="tiles">${tile('stories', c.stories ?? '--')}${tile('headlines read', c.headlines ?? '--')}${tile('repeats joined', c.repeated ?? '--')}
        ${tile('too old', c['too old'] ?? '--')}${tile('not news', c['not news'] ?? '--')}</div>
      <h3>Coming events</h3>${table(d.events, [['When', e => h`${at(e.ts)}${e.sure_time ? '' : h`<div class="meta">usual time</div>`}`],
        ['Event', e => h`<b>${e.country}</b> ${e.title}`], ['Impact', e => e.impact === 'High' ? tag('high', 'bad') : tag(e.impact.toLowerCase())],
        ['Moves directly', e => few(e.direct) || '--'], ['All markets', e => e.wide ? 'can move' : '--'],
        ['New trades', e => e.impact !== 'High' || !e.direct.length || (e.country === 'INR' && d.india.mode !== 'block') || !e.blocks ? 'not stopped' : `stopped ${d.blackout_min} min before and after`]],
        'No big events are known for the next days.')}
      <h3>Stories, newest first</h3>${table(d.stories, [['Story', s => h`${web(s.link) ? h`<a href="${s.link}" style="color:inherit" target="_blank" rel="noopener noreferrer">${s.title}</a>` : s.title}
          <div class="meta">${s.dated ? ago(s.ts) : 'no date'}</div>`],
        ['Reported by', s => h`${s.publishers.length > 1 ? tag(`${s.publishers.length} publishers`, 'good') : ''} ${few(s.publishers)}`],
        ['Sounds', s => s.sentiment > 0.15 ? tag('good', 'good') : s.sentiment < -0.15 ? tag('bad', 'bad') : tag('neutral')],
        ['About', s => few(s.markets) || '--']], 'No news has been read yet.')}
      <h3>News sources, since Chronos started</h3>${table(d.sources, [['Source', s => h`<b>${s.source}</b>`], ['Worked', s => pct(s.success, 0), 1],
        ['Recent news in the last answer', s => s.sent == null ? '--' : `${s.useful} of ${s.sent}`, 1], ['Last worked', s => ago(s.last_ok)],
        ['Last error', s => s.last_error || '--'],
        ['Now', s => s.failures_in_a_row ? tag('not working', 'bad') : s.sent != null && !s.useful ? tag('nothing useful', 'amber') : tag('ok', 'good')]], 'No source has been asked yet.')}`; } },

  india: { name: 'Indian Markets', every: 60000,
    top: () => h`<h2>Indian Markets</h2><p>Figures from NSE India, to look at only. They are 1 to 3 minutes late while the market is
      open. NSE does not allow them in paper trading, so Chronos never uses them for a setup, a vote or a trade.</p>
      <div class="row"><label>NSE symbol<input id="i-s" maxlength="20" placeholder="RELIANCE"></label>${btn('Show stock', 'nsestock', '', 'primary')}</div>`,
    load: async () => { const d = await api('india');
      if (d.on) api('india/watch').then(w => { const first = !nseWatch; nseWatch = w.stocks; if (first && cur === 'india') draw(); }).catch(() => {});
      return d; },
    view: d => { if (!d.on) return h`<div class="note">This screen is switched off. To switch it on, add the line NSE_VIEW=true to the .env file and start Chronos again.</div>`;
      const m = d.market.records[0], v = m && m.values, b = v && v.breadth, n = d.indices.records.find(r => r.instrument === 'NIFTY 50');
      const cell = r => h`<b>${r.symbol}</b><div class="meta">${r.name}</div>`, day = x => sign(x, 2, '%');
      const stocks = (rows, extra = []) => table(rows, [['Stock', cell], ['Price', r => num(r.last), 1], ['Today', r => day(r.pct), 1], ...extra, ['', r => btn('Show', 'nsestock', r.symbol)]], 'None.');
      const index = (part, sorted) => h`${part.error ? h`<div class="note">${part.error}</div>` : ''}${table(sorted ? [...part.records].sort((a, c) => (c.values.pct ?? -99) - (a.values.pct ?? -99)) : part.records,
        [['Index', r => h`<b>${r.instrument}</b> ${r.validation === 'ok' ? '' : tag(r.validation, 'amber')}`], ['Now', r => num(r.values.last), 1], ['Today', r => day(r.values.pct), 1],
          ['Low', r => num(r.values.low), 1], ['High', r => num(r.values.high), 1], ['', r => NSEAGE(r)]], 'No figures.')}`;
      return h`${d.holiday ? h`<div class="note">NSE is closed today: ${d.holiday}.</div>` : ''}
      ${d.holidays_known ? '' : h`<p class="meta">Chronos has no list of NSE's holidays for this year. On a holiday the figures below are marked old.</p>`}
      <div class="tiles">${n ? [tile('NIFTY 50', num(n.values.last)), tile('today', day(n.values.pct))] : ''}
        ${b ? [tile('stocks up', num(b.up, 0)), tile('stocks down', num(b.down, 0)), tile('at a 52-week high', num(v.new_highs, 0)), tile('at a 52-week low', num(v.new_lows, 0)), tile('India VIX, expected swings', num(v.vix.last))] : ''}</div>
      ${m ? h`<p class="meta">${NSEAGE(m)} NSE's time: ${at(m.ts)}. Up and down count ${num(b.count, 0)} ${b.group}. ${m.validation === 'ok' ? '' : tag(m.validation, 'amber')}</p>` : h`<div class="note">${d.market.error}</div>`}
      ${v && v.flagged.length ? h`<div class="note">Left out of the lists because the change shown looks like a share split or bonus, not a real move: ${v.flagged.map(f => `${f.name} (${signed(f.pct, 1)}%)`).join(', ')}.</div>` : ''}
      ${nseStock ? nseView(nseStock) : ''}
      <h3>Main indices</h3>${index(d.indices)}<h3>Sectors, best first</h3>${index(d.sectors, true)}
      ${v ? h`<h3>Biggest gains in ${v.movers_of || 'the index'}</h3>${stocks(v.gainers)}<h3>Biggest falls in ${v.movers_of || 'the index'}</h3>${stocks(v.losers)}
        <h3>Most money traded</h3>${stocks(v.by_value, [['Value', r => `₹${num(r.valueCrore, 0)} crore`, 1]])}
        <h3>Most shares traded</h3>${stocks(v.by_volume, [['Shares', r => `${num(r.volume, 1)} ${r.volumeUnit || ''}`, 1]])}
        <h3>New 52-week highs, most traded</h3>${stocks(v.highs)}<h3>New 52-week lows, most traded</h3>${stocks(v.lows)}` : ''}
      <h3>Chronos's Indian stocks, as NSE shows them</h3>${nseWatch ? table(Object.entries(nseWatch), [['Stock', r => h`<b>${r[0]}</b>`],
        ['Price', r => r[1].error ? '--' : num(r[1].records[0].values.last), 1], ['Today', r => r[1].error ? '--' : day(r[1].records[0].values.pct), 1],
        ['52-week low', r => r[1].error ? '--' : num(r[1].records[0].values.year_low), 1], ['52-week high', r => r[1].error ? '--' : num(r[1].records[0].values.year_high), 1],
        ['', r => r[1].error ? r[1].error : NSEAGE(r[1].records[0])], ['', r => r[1].error ? '' : btn('Show', 'nsestock', r[0])]], 'None on the list.') : none('Loading…')}
      <h3>Source</h3>${table(d.sources, [['Source', s => ({ 'nse.live': 'NSE market data', 'nse.eod': 'NSE daily history' })[s.source]], ['Answers', s => num(s.answers, 0), 1], ['Failures', s => num(s.failures, 0), 1],
        ['Last worked', s => ago(s.last_ok)], ['Now', s => s.failures_in_a_row ? tag('not working', 'bad') : tag('ok', 'good')]], 'Not asked yet.')}
      <p class="meta">Source: National Stock Exchange of India (NSE). For information and learning only, not investment advice.</p>`; } },

  data: { name: 'Data Health', every: 10000,
    top: () => h`<h2>Data Health</h2><p>How well each price source is working and what is wrong with the prices it sent.
      This screen only reports. It does not block or change trades.</p>`,
    load: () => api('data_health'),
    view: d => h`<div class="tiles">${tile('price series checked', d.series.length)}${tile('to check', d.to_check)}</div>
      <h3>Price sources, last 7 days of use</h3>${table(d.sources, [['Source', s => h`<b>${s.source}</b>`],
        ['Worked', s => pct(s.success, 1), 1], ['Answers', s => num(s.answers, 0), 1], ['Failures', s => num(s.failures, 0), 1],
        ['Usual time', s => s.typical_ms == null ? '--' : num(s.typical_ms, 0) + ' ms', 1],
        ['Slow time', s => s.slow_ms == null ? '--' : num(s.slow_ms, 0) + ' ms', 1],
        ['Last worked', s => ago(s.last_ok)],
        ['Last error', s => s.last_error ? h`${s.last_error}<div class="meta">${ago(s.last_error_at)}</div>` : '--'],
        ['Now', s => s.failures_in_a_row >= 3 ? tag('failing', 'bad') : s.failures_in_a_row ? tag('last try failed', 'amber') : tag('ok', 'good')]],
        'No prices have been downloaded yet.')}
      <h3>Price series, last 24 hours</h3>${table(d.series, [['Market', s => h`<b>${s.symbol}</b> ${s.interval}<div class="meta">${s.source}, ${ago(s.checked)}</div>`],
        ['Candles', s => s.candles, 1], ['Missing', s => s.missing, 1], ['Maybe missing', s => s.maybe_missing, 1],
        ['Repeated', s => s.conflicting ? h`${s.duplicates} (${s.conflicting} disagree)` : s.duplicates, 1],
        ['Damaged', s => s.damaged, 1], ['Wrong order', s => s.out_of_order, 1], ['Off schedule', s => s.off_schedule, 1],
        ['Late by', s => s.late_sec == null ? '--' : num(s.late_sec / 60, 0) + ' min', 1],
        ['', s => s.status === 'ok' ? tag('ok', 'good') : tag('check', 'amber')]], 'No price series has been checked yet.')}` },

  portfolio: { name: 'Portfolio Performance', every: 10000,
    top: () => h`<h2>Portfolio Performance</h2><p>Your trades and what they have made. Different accounts are never added together.</p>`,
    load: () => Promise.all([api('analytics?account=paper'), fetch('/api/status').then(r => r.json()), api('overview'), api('money'), api('orders')]),
    view: ([d, s, o, m, { orders }]) => { const auto = o.safety.auto_account === 'mt5';
      const mt5 = auto || o.safety.mt5_enabled || m.mt5.all.trades ? mt5Account(o.mt5, m.mt5, orders, auto) : '', paper = () => paperAccount(d, s, auto);
      // paper is switched off then: shown only until its last trade closes
      return auto ? h`${mt5}${s.open_positions.length ? paper() : ''}` : h`${paper()}${mt5}`; } },

  money: { name: 'Profit & Loss', every: 10000,
    top: () => h`<h2>Profit &amp; Loss</h2><p>All the money made, all the money lost and what is left, after costs. Different
      accounts are never added together.</p>`,
    load: () => Promise.all([api('money'), api('overview')]),
    view: ([d, o]) => { const auto = o.safety.auto_account === 'mt5', mt5 = d.mt5.all.trades || d.mt5.unknown || d.mt5.open_trades
        ? moneyOf(d.mt5, 'MT5 demo account') : h`<h3>MT5 demo account</h3>${none('No MT5 trades yet.')}`;
      return auto ? h`${mt5}`
        : h`${moneyOf(d.paper, 'Paper account')}${mt5}`; } },

  journal: { name: 'Trade Journal', every: 10000,
    top: () => h`<h2>Trade Journal</h2>`,
    load: () => Promise.all([fetch('/api/journal').then(r => r.json()), api('overview')]),
    view: ([d, o]) => { const auto = o.safety.auto_account === 'mt5';
      if (auto) return h`${mt5Results(o.mt5.results, o.mt5.currency) || none('No finished MT5 trades yet.')}`;
      return paperJournal(d); } },

  system: { name: 'System Health', every: 10000,
    top: () => h`<h2>System Health</h2><p>Is Chronos itself working? Trades are only followed while Chronos runs and the PC is awake; an MT5 stop and target stay at the broker.</p>`,
    load: () => api('system'),
    view: d => { const S1 = { ok: 'good', warn: 'amber', bad: 'bad' }, gb = b => b == null ? '--' : b >= 2 ** 30 ? num(b / 2 ** 30, 1) + ' GB' : num(b / 2 ** 20, 0) + ' MB', m = d.memory;
      const n = d.checks.filter(c => c.state === 'bad' || c.state === 'warn').length;
      return h`<div class="tiles">${tile('things to look at', n)}${tile('running since', ago(d.started))}${tile('memory Chronos uses', m ? gb(m.chronos) : 'not measured')}
        ${tile('memory left on the PC', m ? gb(m.left) : 'not measured')}${tile('history file', gb(d.database))}</div>
      ${table(d.checks, [['Check', c => h`<b>${c.name}</b>`], ['', c => tag({ ok: 'ok', warn: 'look at this', bad: 'problem' }[c.state] || 'unknown', S1[c.state])], ['Details', c => c.text]], '')}
      <h3>Memory Chronos uses, in MB</h3>${d.memory_curve.length > 1 ? h`${line(d.memory_curve.map(p => p.mb), { unit: ' MB', label: 'Memory used by Chronos in MB', x: i => at(d.memory_curve[i].t) })}
        <p class="meta">Measured once a minute since Chronos started, for the last 24 hours.</p>` : none('The chart appears after two minutes.')}
      <h3>Background jobs</h3>${table(d.jobs, [['Job', j => j.what], ['Last seen', j => ago(j.last)], ['Rounds', j => num(j.times, 0), 1], ['Errors', j => num(j.errors, 0), 1],
        ['Last error', j => j.last_error ? h`${j.last_error}<div class="meta">${ago(j.last_error_at)}</div>` : '--'], ['', j => tag(j.state, { ok: 'good', stuck: 'bad' }[j.state] || 'amber')]], '')}
      ${d.recorder ? h`<h3>Order book recording</h3><p class="meta">Collected to study later. Chronos does not trade on it. ${gb(d.recorder.bytes)} so far. ${d.recorder.error || ''}</p>
        ${table(Object.entries(d.recorder.symbols), [['Market', r => h`<b>${r[0]}</b>`], ['Book changes', r => num(r[1].events, 0), 1], ['Trades', r => num(r[1].trades, 0), 1], ['Futures messages', r => num(r[1].futures, 0), 1],
          ['Book started again', r => num(r[1].restarts, 0), 1], ['Newest', r => ago(r[1].last)]], 'Nothing yet.')}` : ''}
      <h3>Models on this PC</h3>${list(Object.entries(d.models).map(([k, v]) => `${k}: ${v}`))}
      <h3>Starts and crashes</h3>${table(d.log, [['When', x => at(x.ts)], ['', x => tag(x.kind, { started: 'info', crash: 'bad', error: 'amber' }[x.kind])], ['What', x => x.text]],
        'Nothing is written down yet.')}<p class="meta">Details are in data_store/crash.log.</p>`; } },
};

/* what each screen shows, and the time of its newest data (not of the page) */
const newest = a => Math.max(0, ...a.filter(Boolean)) || null;
const KIND = { live: ['live', 'good'], paper: ['pretend money', 'info'], saved: ['saved records', ''], estimate: ['estimate', 'amber'], simulated: ['simulated', 'amber'],
  look: ['delayed, to look at only', 'amber'] };
const ABOUT = {
  scanner: [['live'], ([o, m]) => newest((m.market || []).filter(x => !x.unselected && x.market_open).map(x => x.ts))],
  candidates: [['live', 'estimate'], d => newest(d.candidates.map(c => c.detected_at))],
  entry: [['live'], d => newest(d.candidates.map(c => c.detected_at))],
  exit: [['live', 'paper']], time: [['simulated']], risk: [['live', 'paper'], d => d.ts],
  together: [['live', 'estimate'], d => d.ts], research: [['simulated'], ([l]) => newest(l.studies.map(s => s.created))],
  size: [['estimate']], approval: [['live']], execution: [['saved'], ([d]) => newest(d.orders.map(o => o.updated))],
  alerts: [['saved'], d => newest(d.alerts.map(a => a.ts))], strategies: [['paper', 'saved'], d => newest(d.curve.map(p => p.t))],
  council: [['saved', 'estimate']], skeptic: [['saved'], d => newest(d.recent.map(n => n.ts))],
  news: [['live', 'estimate'], d => newest(d.sources.map(s => s.last_ok))],
  india: [['look'], d => newest(((d.market || {}).records || []).map(r => r.ts))], data: [['live'], d => newest(d.series.map(s => s.checked))],
  money: [['paper', 'saved'], ([d]) => d.ts],
  portfolio: [['paper'], ([d]) => newest(d.curve.map(p => p.t))], journal: [['paper', 'saved'], ([d]) => newest(d.journal.map(t => +t.closed_at || 0))],
  system: [['live'], d => d.ts],
};
let loaded = 0, dataAt = null, failed = false;
function fresh() {
  const el = $('d-fresh');
  if (!el || !cur) return;
  const [kinds, when] = ABOUT[cur], late = S[cur].every && loaded && Date.now() / 1000 - loaded > Math.max(30, 4 * S[cur].every / 1000);
  const html = put(h`${kinds.map(k => tag(...KIND[k]))} ${when && loaded ? `Newest data: ${dataAt ? ago(dataAt) : 'none yet'}. ` : ''}${loaded ? `Screen updated ${ago(loaded)}.` : ''}
    ${late || failed ? tag('not updating', 'bad') : ''}`);
  if (el._html !== html) el.innerHTML = el._html = html;
}
setInterval(fresh, 1000);

/* ---------------- actions ---------------- */
const val = id => $(id).value, opt = id => val(id) === '' ? undefined : +val(id);
async function makeTicket(cid, body = {}) {
  const t = await api(`candidates/${cid}/ticket`, body);
  picked = t.id; show('approval');
}
const A = {
  scan: async () => { await api('scan', {}); toast('Scan started'); },
  chart: s => openViewer(s),
  ticket: id => makeTicket(id),
  exitplan: () => { if (!val('x-c')) throw new Error('no confirmed setup to plan for');
    return makeTicket(val('x-c'), { adapter: val('x-a'), stop_rule: val('x-r') || undefined, stop_value: opt('x-v'),
      target_r: opt('x-t'), max_hold_min: opt('x-m') }); },
  approve: async id => { const o = cache[id];
    const r = await api(`orders/${id}/approve`, { fingerprint: o.fingerprint }); picked = id;
    toast(r.ok ? (o.adapter === 'mt5' ? 'Order approved and queued for MT5' : `Paper order filled: ${o.symbol}`) : 'Order failed: ' + ((r.result || r).error || r.state));
    refreshStatus(); },
  decline: async id => { await api(`orders/${id}/decline`, {}); toast('Order declined'); },
  close: async id => { const r = await (await fetch('/api/close/' + encodeURIComponent(id), { method: 'POST' })).json();
    toast(r.closed ? 'Position closed' : 'Could not close: it may already be closed'); refreshStatus(); },
  closemt5: async id => { if (confirm('Close this MT5 position at the market price?')) {
    await api(`orders/${id}/close`, {}); toast('Close sent to MT5'); } },
  trace: async id => { const t = await api('trace/' + id);
    traceOut = h`<div class="dk"><h2>History of ${id}</h2>${table(t.events, [['When', e => at(e.ts)], ['Stage', e => words(e.stage)],
      ['What happened', e => e.message]], 'No events.')}${btn('Hide', 'untrace')}</div>`; draw();
    $('d-trace').scrollIntoView({ block: 'nearest' }); },
  untrace: () => { traceOut = ''; },
  frame: iv => { frame = iv; },
  nsestock: async s => { const q = s || val('i-s').trim(); if (!q) throw new Error('type an NSE symbol first');
    nseStock = await api('india/stock/' + encodeURIComponent(q)); await draw(); const el = $('i-stock'); if (el) el.scrollIntoView({ block: 'nearest' }); },
  nsehide: () => { nseStock = null; },
  region: r => { region = r; localStorage.setItem('region', r); },
  study1: id => { lab = id; },
  study: async () => { await api('study', { symbol: val('t-s'), interval: val('t-i'), bars: opt('t-b'), runs: opt('t-n'), seed: opt('t-seed'),
    risk_pct: opt('t-r'), miss_rate: (opt('t-miss') || 0) / 100, extra_cost_r: opt('t-x') || 0 }); toast('Study started'); },
  simulate: async () => { if (!val('t-c')) throw new Error('there is no active setup to simulate');
    const id = val('t-c'); $('t-sim').innerHTML = put(none('Simulating…'));
    try { const r = await api(`candidates/${id}/simulate`, { runs: opt('t-n'), seed: opt('t-seed') });
      if ($('t-sim')) $('t-sim').innerHTML = put(simResult(r)); }
    catch (e) { if ($('t-sim')) $('t-sim').innerHTML = ''; throw e; } },
  size: async () => { const r = await api('size', { symbol: val('z-s'), side: val('z-d'), entry: opt('z-e'), stop: opt('z-l'),
      target: opt('z-t'), risk_pct: opt('z-r') }), z = r.size;
    sizeOut = h`<div class="tiles">${tile(z.unit, fmt(z.qty))}${tile('loss at the stop, costs in', '$' + num(z.risk_amount))}
      ${tile('position value', '$' + num(z.notional))}${tile('margin', '$' + num(z.margin))}${tile('estimated costs', '$' + num(z.est_costs))}</div>
      <p>Limited by ${z.limited_by}. Target used: ${fmt(r.target)}. Price now: ${fmt(r.price_now)} (${source(r.data_source)}).</p>
      ${z.problems.length ? h`<div class="note">${z.problems.join('; ')}</div>` : ''}
      <p>Risk check: ${tag(r.risk.verdict, r.risk.verdict === 'PASS' ? 'good' : 'bad')} ${r.risk.reasons.join('; ')}</p>`; },
  reconcile: async () => { issues = (await api('reconcile')).issues; },
  rule: async () => { await api('alerts/rules', { symbol: val('a-s'), kind: val('a-k'), level: opt('a-l') }); toast('Price alert added'); },
  unrule: id => api('alerts/rules/' + encodeURIComponent(id), null, 'DELETE'),
  ack: () => api('alerts/ack', {}),
  rollback: async () => { if (confirm('Bring back the model from before the last promotion? The current one is kept as a backup.'))
    toast((await api('intelligence/rollback', { confirm: true })).message); },
  promote: async () => { if (confirm('Let the challenger replace the champion? The old model is kept as a backup.'))
    toast((await api('intelligence/promote', { confirm: true })).message); },
  streak: async () => { if (confirm('Reset the count of losses in a row? New trades will be allowed again.'))
    await api('reset_streak', { confirm: true }); },
  halt: async () => { const r = await api('kill', {}); toast(`Trading halted. Orders cancelled: ${r.cancelled}. Open positions are still managed.`); await overview(); },
  resume: async () => { if (confirm('Allow new orders again? Auto-trade stays off.')) { await api('resume', { confirm: true }); await overview(); } },
};
document.addEventListener('click', async e => {
  const b = e.target.closest('[data-act]');
  if (!b) return;
  b.disabled = true;
  try { await A[b.dataset.act](b.dataset.arg); } catch (err) { toast('❌ ' + err.message); }
  b.disabled = false;
  if (cur) draw();
});

document.addEventListener('change', e => { if (e.target.id === 'x-c' && cur) draw(); });

/* ---------------- tabs ---------------- */
let cur = '', timer = null, turn = 0, more = false;
/* the everyday screens, in this order; every other one is under "More" */
const MAIN = ['portfolio', 'money', 'journal', 'alerts', 'time', 'research', 'strategies', 'system'];
const REST = Object.keys(S).filter(k => !MAIN.includes(k));
function menu() {
  /* the open screen stays visible in the menu, even when it belongs under "More" */
  document.querySelectorAll('#desknav .rest').forEach(b => { b.hidden = !more && b.dataset.tab !== cur; });
  $('more').firstChild.textContent = more ? 'Less' : 'More';
  $('more').setAttribute('aria-expanded', more);
}
function show(id) {
  const was = cur;
  cur = S[id] ? id : '';
  document.body.classList.toggle('desk', !!cur);
  $('desk').classList.toggle('on', !!cur);
  document.querySelectorAll('#desknav [data-tab]').forEach(b => {
    b.classList.toggle('on', b.dataset.tab === cur);
    b.setAttribute('aria-pressed', b.dataset.tab === cur); });
  menu();
  clearInterval(timer);
  traceOut = ''; issues = null;
  if (location.hash.slice(1) !== cur) history.replaceState(null, '', '#' + cur);
  if (!cur) { window.dispatchEvent(new Event('resize')); if (was) refreshPanes(); return; }
  $('d-top').innerHTML = put(S[cur].top());
  $('d-main').innerHTML = put(none('Loading…'));
  loaded = 0; dataAt = null; failed = false; fresh();
  draw();
  if (S[cur].every) timer = setInterval(() => { if (!document.hidden) draw(); }, S[cur].every);
}
async function draw() {
  const id = cur, me = ++turn;
  let out;
  try { const d = await S[id].load(); if (me !== turn || id !== cur) return;
    Object.keys(charts).forEach(k => delete charts[k]); out = S[id].view(d);
    loaded = Date.now() / 1000; failed = false; dataAt = ABOUT[id][1] ? ABOUT[id][1](d) : null; }
  catch (e) { if (me !== turn || id !== cur) return; failed = true; out = h`<div class="note">Could not load this section: ${e.message}</div>`; }
  fresh();
  const box = $('d-main'), html = put(out);
  if (box._html !== html || !box.childElementCount) {      /* keep opened details and hover alive */
    const open = [...box.querySelectorAll('details')].map(x => x.open);
    box.innerHTML = html; box._html = html;
    [...box.querySelectorAll('details')].forEach((x, i) => { if (i < open.length) x.open = open[i]; });
  }
  if ($('d-trace')._html !== put(traceOut)) $('d-trace').innerHTML = $('d-trace')._html = put(traceOut);
}
async function overview() {
  try {
    const o = await api('overview'), s = o.safety, set = (k, n) => {
      const b = document.querySelector(`[data-tab="${k}"] .n`); if (b) b.textContent = n || ''; };
    set('candidates', o.candidates.confirmed); set('approval', o.waiting_orders); set('alerts', o.alerts_unread);
    $('more').querySelector('.n').textContent = o.waiting_orders ? `${o.waiting_orders} to approve` : '';
    const m = $('mode');
    m.className = s.killed ? 'halt' : '';
    m.textContent = s.killed ? `HALTED: ${s.killed}` : s.live_allowed ? 'REAL MONEY ALLOWED'
      : `${s.auto_account === 'mt5' ? 'PRETEND MONEY' : 'PAPER TRADING'}${s.auto_trade ? s.auto_account === 'mt5' ? ', auto on MT5 demo' : ', auto on' : ''}${s.mt5_enabled && s.auto_account !== 'mt5' ? ', MT5 demo on' : ''}`;
    if (!o.audit.intact) m.textContent += ', history was altered';
    if (o.save_error) m.textContent += ', saving failed';
    $('halt').innerHTML = put(s.killed ? btn('Resume trading', 'resume') : btn('■ Halt trading', 'halt', '', 'danger'));
  } catch (e) { $('mode').textContent = 'server not reachable'; }
}
window.desk = { show, ticket: id => { picked = id; show('approval'); } };

$('desknav').innerHTML = put(h`<button data-tab="">Terminal</button>${[...MAIN, ...REST].map(k =>
  h`<button data-tab="${k}" class="${MAIN.includes(k) ? '' : 'rest'}">${S[k].name}<span class="n"></span></button>`)}
  <button id="more" aria-expanded="false">More<span class="n"></span></button>
  <span class="right"><span id="mode">…</span><span id="halt"></span></span>`);
menu();
$('desknav').addEventListener('click', e => {
  if (e.target.closest('#more')) { more = !more; return menu(); }
  const b = e.target.closest('[data-tab]'); if (b) show(b.dataset.tab); });
overview();
setInterval(() => { if (!document.hidden) overview(); }, 5000);
window.addEventListener('hashchange', () => show(location.hash.slice(1)));
/* the terminal fills in the list of markets first */
const wait = setInterval(() => { if (WATCH.length) { clearInterval(wait); show(location.hash.slice(1)); } }, 100);
})();
