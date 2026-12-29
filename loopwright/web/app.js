'use strict';
const $ = s => document.querySelector(s), esc = s => String(s).replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const num = (v, d = 4) => v === null || v === undefined ? '–' : Math.abs(v) >= 1e5 ? v.toExponential(2) : +(+v).toPrecision(d) + '';
const h = (tag, text) => { const e = document.createElement(tag); e.textContent = text; return e; };
const btn = (text, fn, cls = '') => { const b = h('button', text); b.onclick = fn; b.className = cls; return b; };
const form = parent => { const f = h('div', ''); f.className = 'form'; parent.append(f); return f; };
function field(f, label, value, set, choices) {
  const l = h('label', label); let i;
  if (choices) { i = document.createElement('select'); for (const c of choices) { const o = h('option', c === '' ? '(none)' : c); o.value = c; i.append(o); } i.value = value; }
  else { i = document.createElement('input'); if (typeof value === 'boolean') { i.type = 'checkbox'; i.checked = value; } else i.value = typeof value === 'number' ? num(value, 5) : value; }
  i.id = 'f' + (field.n = (field.n || 0) + 1); l.htmlFor = i.id; i.onchange = () => set(i.type === 'checkbox' ? i.checked : i.value); f.append(l, i); return i;
}
let CAT, S, live, since = 0, epoch = -1, loop = 0, tab = 'Tuning', fitted = null, toastTimer, lesson = null, busy = false;
const trend = new Trend($('#trend'), $('#readout'));
function toast(t, bad) { const e = $('#toast'); e.textContent = t; e.className = 'show'; e.style.background = bad ? 'var(--warn)' : ''; clearTimeout(toastTimer); toastTimer = setTimeout(() => e.className = '', bad ? 5000 : 2500); }
async function cmd(name, args = {}, quiet) {
  try {
    const r = await fetch('/api/command', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({cmd: name, args})}), d = await r.json();
    if (d.error) { toast(d.error, 1); if (!quiet) renderTab(); return null; }
    apply(d.state); if (!quiet) renderTab(); return d.result ?? true;
  } catch { toast('No answer from the simulator. Is it still running?', 1); return null; }
}
function apply(s) {
  const fresh = !S || s.epoch !== S.epoch, shape = fresh || s.strategy.key !== S.strategy.key; S = s;
  $('#run').textContent = s.running ? 'Pause' : 'Run'; $('#run').className = s.running ? '' : 'primary'; $('#speed').value = s.speed;
  if (fresh) { fitted = null; if (!Builder.dirty) Builder.spec = null;
    trend.span = s.trend; trend.lo = 0; trend.hi = 100; scale(); $('#span').innerHTML = [.25, .5, 1, 2, 4].map(k => `<option value="${k * s.trend}">${num(k * s.trend)} min</option>`).join(''); $('#span').value = s.trend; }
  if (shape) { loop = 0; const custom = !s.key; $('#model').innerHTML = CAT.models.map(m => `<option value="${m.key}">${esc(m.name)}</option>`).join('') + (custom ? `<option value="" selected>${esc(s.model.name || 'My process')}</option>` : ''); $('#model').value = s.key || '';
    $('#strategy').innerHTML = CAT.strategies.map(t => `<option value="${t.key}" ${t.needs_pv > s.pvs.length ? 'disabled' : ''}>${esc(t.title)}</option>`).join(''); $('#strategy').value = s.strategy.key; faces(); legend(); tabs(); }
}
function legend() {
  const C = ['--s1', '--s2', '--s3', '--s4'], q = [];
  S.pvs.forEach((p, i) => q.push({key: 'pv' + (i + 1), label: p.name, units: p.units, low: p.low, high: p.high, upper: 1, color: C[i]}));
  S.loops.forEach((l, i) => { if (l.pv_index >= 0 && l.pv_index < S.pvs.length) q.push({key: 'sp' + (i + 1), label: 'SP ' + l.title, units: l.span[2], low: l.span[0], high: l.span[1], upper: 1, color: C[l.pv_index], dash: [5, 4]}); });
  S.loops.forEach((l, i) => q.push({key: 'out' + (i + 1), label: 'OUT ' + l.name, units: '%', color: i ? '--o2' : '--o1'}));
  if (S.strategy.key === 'split-range') for (const i of [1, 2]) q.push({key: 'mv' + i, label: 'MV' + i, units: '%', color: i > 1 ? '--s2' : '--s3', dash: [2, 3]});
  q.push({key: 'load1', label: 'LOAD1', units: '%', color: '--l1', dash: [8, 3]}, {key: 'load2', label: 'LOAD2', units: '%', color: '--l2', dash: [8, 3]});
  trend.series = q; trend.hidden = new Set(['load2']); const el = $('#legend'); el.innerHTML = '';
  for (const s of q) { const b = btn('', () => { trend.hidden.has(s.key) ? trend.hidden.delete(s.key) : trend.hidden.add(s.key); b.classList.toggle('off'); trend.draw(); }); b.innerHTML = `<i style="background:var(${s.color})"></i>${esc(s.label)}`; b.classList.toggle('off', trend.hidden.has(s.key)); el.append(b); }
}
function faces() {
  const el = $('#faces'); el.innerHTML = '';
  S.loops.forEach((l, i) => {
    const d = h('div', ''); d.className = 'face'; const modes = ['MAN', 'AUTO', ...(l.has_cas ? ['CAS'] : [])];
    d.innerHTML = `<h2>${esc(l.name)} <span>${esc(l.title)}</span></h2><div class="range">Range ${num(l.span[0])} to ${num(l.span[1])} ${esc(l.span[2])}</div><div class="modes">${modes.map(m => `<button data-m="${m}">${m}</button>`).join('')}</div>
      <div class="gauge">${[['PV', '--s1'], ['SP', '--dim'], ['OUT', '--o1']].map(([n, c]) => `<span>${n}</span><div class="track"><b data-b="${n}" style="background:var(${c})"></b></div><span class="num" data-v="${n}"></span>`).join('')}</div>
      ${['SP', 'OUT'].map(n => `<div class="entry"><span>${n}</span><button data-j="${n}-" aria-label="Lower ${n}">−</button><input data-e="${n}" aria-label="New ${n}" placeholder="new ${n}, ${n === 'SP' ? esc(l.span[2]) : '%'}"><button data-j="${n}+" aria-label="Raise ${n}">+</button></div>`).join('')}
      <div class="stats"></div><div class="alarm"></div>`;
    const put = (n, v) => cmd(n === 'SP' ? 'set_sp' : 'set_out', {loop: i, value: v}, 1), [lo, hi] = l.span;
    d.onclick = e => { const m = e.target.dataset.m, j = e.target.dataset.j; if (m) cmd('set_mode', {loop: i, mode: m}, 1); if (j) { const n = j.slice(0, -1), s = j.endsWith('+') ? 1 : -1, c = live.loops[i]; put(n, n === 'SP' ? c.sp + s * (hi - lo) / 100 : c.out + s); } };
    d.querySelectorAll('[data-e]').forEach(x => x.onkeydown = e => { if (e.key === 'Enter' && x.value.trim()) { put(x.dataset.e, x.value); x.value = ''; } }); el.append(d);
  });
  const d = h('div', ''); d.className = 'face'; d.id = 'dist'; d.innerHTML = '<h2>Disturbances</h2>';
  for (const i of [0, 1]) { const r = h('div', ''); r.className = 'row'; r.style.marginBottom = '6px'; const name = h('span', 'LOAD' + (i + 1)), val = h('span', ''); val.className = 'num'; val.dataset.load = i; val.style.minWidth = '46px'; const jump = k => () => cmd('set_load', {i, value: S.loads[i].base + k}, 1), a = btn('Auto', () => cmd('set_load', {i, on: !S.loads[i].on, ...(Object.values(S.loads[i].auto).some(v => v === true) ? {} : {walk: true})}, 1)); a.dataset.auto = i;
    r.append(name, val, btn('−5', jump(-5)), btn('+5', jump(5)), a); d.append(r); }
  if (!S.strategy.uses_mv2) { const r = h('div', ''); r.className = 'row'; const v = h('span', ''); v.className = 'num'; v.id = 'mv2'; v.style.minWidth = '46px'; r.append(h('span', 'MV2'), v, btn('−5', () => cmd('set_mv2', {value: S.mv2 - 5}, 1)), btn('+5', () => cmd('set_mv2', {value: S.mv2 + 5}, 1))); d.append(r); }
  const used = (S.model.blocks || []).flatMap(b => Object.values(b.inputs || {}));
  for (const i of [0, 1]) if (used.includes('DI' + (i + 1))) d.append(btn(`Switch DI${i + 1}`, () => cmd('set_di', {i, on: !S.di[i]}, 1)));
  const lamps = h('div', ''); lamps.id = 'lamps'; d.append(lamps); el.append(d);
}
function paint() {
  $('#time').textContent = live.t.toFixed(1) + ' min';
  document.querySelectorAll('#faces .face:not(#dist)').forEach((d, i) => {
    const c = live.loops[i], l = S.loops[i]; if (!c || !l) return; const [lo, hi, u] = l.span, p = v => Math.max(0, Math.min(100, 100 * (v - lo) / (hi - lo)));
    d.querySelectorAll('[data-m]').forEach(b => b.classList.toggle('on', b.dataset.m === c.mode));
    for (const [n, w, t] of [['PV', p(c.pv), num(c.pv) + ' ' + u], ['SP', p(c.sp), num(c.sp) + ' ' + u], ['OUT', c.out, c.out.toFixed(1) + ' %']]) { d.querySelector(`[data-b=${n}]`).style.width = w + '%'; d.querySelector(`[data-v=${n}]`).textContent = t; }
    const m = c.metrics; d.querySelector('.stats').textContent = `IAE ${num(m.iae, 3)}   overshoot ${m.overshoot.toFixed(0)} %   valve travel ${num(m.travel, 3)} %`;
    d.querySelector('.alarm').textContent = [...c.alarms.map(a => 'Alarm ' + a), ...(live.active === i ? ['In control'] : [])].join(', ');
  });
  document.querySelectorAll('[data-load]').forEach(e => e.textContent = live.load[e.dataset.load].toFixed(1) + ' %'); document.querySelectorAll('[data-auto]').forEach(b => b.classList.toggle('on', S.loads[b.dataset.auto].on));
  if ($('#mv2')) $('#mv2').textContent = live.mv[1].toFixed(1) + ' %'; $('#lamps').innerHTML = live.dos.map(d => `<div class="${d.on ? 'alarm' : 'dim'}">${esc(d.name)}: ${d.on ? 'ON' : 'off'}</div>`).join('');
}
async function poll() {
  try {
    const d = await (await fetch(`/api/live?since=${since}&epoch=${epoch}`)).json();
    if (S.rev !== d.rev) { const old = S; apply(await (await fetch('/api/state')).json()); if (JSON.stringify(old.result) !== JSON.stringify(S.result) || old.relay !== S.relay) renderTab(); }
    if (d.epoch === S.epoch) { live = d; trend.add(d.rows, d.epoch !== epoch); epoch = d.epoch; since = d.next; trend.future = d.mpc || null; trend.draw(); paint(); }
    if (tab === 'Builder' && !Builder.dirty) { Builder.vals = await (await fetch('/api/inspect')).json(); Builder.showValues(); }
  } catch (e) { if (!poll.warned) toast('Lost contact with the simulator', 1); poll.warned = 1; setTimeout(poll, 1500); return; }
  poll.warned = 0; setTimeout(poll, 80);
}
const scale = () => { $('#ylow').value = trend.lo; $('#yhigh').value = trend.hi; trend.draw(); };
const names = () => ['Tuning', 'Options', 'Strategy', ...(S.strategy.mpc ? ['MPC'] : []), 'Identify', 'Loads', 'Process', 'Builder', 'Lessons', 'Log'];
function tabs() { const n = $('#tabs'); if (!names().includes(tab)) tab = 'Tuning'; n.innerHTML = ''; for (const t of names()) { const b = btn(t, () => { tab = t; tabs(); }); b.setAttribute('role', 'tab'); b.setAttribute('aria-selected', t === tab); n.append(b); } document.body.classList.toggle('big', tab === 'Builder'); renderTab(); }
function picker(el) { if (S.loops.length < 2) return; const r = h('div', ''); r.className = 'row'; r.style.marginBottom = '10px'; S.loops.forEach((l, i) => r.append(btn(l.name, () => { loop = i; fitted = null; renderTab(); }, i === loop ? 'on' : ''))); el.append(r); }
const col = (el, title) => { const d = h('div', ''); if (title) d.append(h('h2', title)); el.append(d); return d; };
const units = JSON.parse(localStorage.getItem('units') || '{"pb":false,"rate":false}');
function renderTab() { const el = $('#body'); if (tab === 'Builder' && $('#builder') && Builder.spec) return; el.innerHTML = ''; TABS[tab](el); }
const useTuning = r => cmd('tune', {loop, K: r.K, Ti: r.Ti, Td: r.Td, form: 'ideal'});
function ruleTable(el, rules) { const t = document.createElement('table'); t.innerHTML = '<tr><th>Rule</th><th>Gain</th><th>Reset, min</th><th>Deriv., min</th><th></th></tr>'; for (const r of rules) { const tr = document.createElement('tr'); tr.innerHTML = `<td>${esc(r.rule)}</td><td>${num(r.K, 3)}</td><td>${r.Ti ? num(r.Ti, 3) : 'off'}</td><td>${num(r.Td, 3)}</td>`; const td = document.createElement('td'); td.append(btn('Use', () => useTuning(r))); tr.append(td); t.append(tr); } el.append(t); }
const TABS = {
  Tuning(el) {
    picker(el); const w = h('div', ''); w.className = 'cols'; el.append(w);
    if (S.strategy.no_pid) { w.append(h('p', 'This strategy does not use PID tuning. Its settings are on the Strategy tab.')); return; }
    const c = S.loops[loop].config, a = col(w, 'PID tuning'), f = form(a), set = k => v => cmd('tune', {loop, [k]: v});
    if (units.pb) field(f, 'Proportional band, %', c.K ? 100 / c.K : 0, v => +v > 0 ? set('K')(100 / v) : toast('Proportional band must be above zero', 1)); else field(f, 'Gain', c.K, set('K'));
    if (units.rate) field(f, 'Reset, repeats/min (0 = off)', c.Ti ? 1 / c.Ti : 0, v => set('Ti')(+v ? 1 / v : 0)); else field(f, 'Reset, min/repeat (0 = off)', c.Ti, set('Ti'));
    field(f, 'Derivative, min', c.Td, set('Td')); field(f, 'Controller action', c.action, set('action'), CAT.choices.action); field(f, 'PV filter, min', c.pv_filter, set('pv_filter'));
    const keep = k => v => { units[k] = v; localStorage.setItem('units', JSON.stringify(units)); renderTab(); }; field(f, 'Show proportional band', units.pb, keep('pb')); field(f, 'Show reset as a rate', units.rate, keep('rate'));
    if (!c.Ti) field(f, 'Manual reset, %', '', v => cmd('set_bias', {loop, value: v}));
    const b = col(w, 'Find tuning automatically'); b.append(h('p', 'The optimiser tries many tunings on a private, noise-free copy of the loop, with a set point step and a load step.'));
    const r = h('div', ''); r.className = 'row'; r.innerHTML = '<select id="goal" aria-label="Goal"><option value="balanced">Balanced</option><option value="tight">Tight control</option><option value="smooth">Smooth valve</option></select><select id="struct" aria-label="Structure"><option>PI</option><option>PID</option></select>';
    const go = btn('Optimise', async () => { go.disabled = true; go.textContent = 'Working…'; const x = await cmd('optimise', {loop, goal: $('#goal').value, structure: $('#struct').value}, 1); go.disabled = false; go.textContent = 'Optimise'; if (x) ruleTable(b, [{rule: `Optimised (score ${num(x.score, 3)}, was ${num(x.before, 3)})`, ...x}]); }, 'primary'); r.append(go); b.append(r);
    const m = col(w, 'Gain scheduling'), g = form(m); field(g, 'Use schedule', c.schedule, set('schedule')); field(g, 'Schedule by', c.schedule_by, set('schedule_by'), CAT.choices.schedule_by);
    const t = document.createElement('table'); t.innerHTML = '<tr><th>Up to, %</th><th>× Gain</th><th>× Reset</th><th>× Deriv.</th></tr>'; const z = c.zones.map(q => [...q]);
    z.forEach((q, i) => { const tr = document.createElement('tr'); q.forEach((v, j) => { const td = document.createElement('td'), x = document.createElement('input'); x.size = 4; x.value = v; x.setAttribute('aria-label', `Zone ${i + 1} column ${j + 1}`); x.onchange = () => { z[i][j] = x.value; set('zones')(z); }; td.append(x); tr.append(td); }); t.append(tr); }); m.append(t);
    const rr = h('div', ''); rr.className = 'row'; if (z.length < 5) rr.append(btn('Add zone', () => set('zones')([...z, [100, 1, 1, 1]]))); if (z.length > 1) rr.append(btn('Remove zone', () => set('zones')(z.slice(0, -1)))); m.append(rr);
  },
  Options(el) {
    picker(el); const w = h('div', ''); w.className = 'cols'; el.append(w); const c = S.loops[loop].config, set = k => v => cmd('tune', {loop, [k]: v});
    const add = (title, list) => { const f = form(col(w, title)); for (const [k, l] of list) field(f, l, c[k], set(k), CAT.choices[k]); };
    if (!S.strategy.no_pid) add('Algorithm', [['form', 'Form'], ['beta', 'Set point weight, P (0–1)'], ['gamma', 'Set point weight, D (0–1)'], ['deriv_filter', 'Derivative filter ratio'], ['antiwindup', 'Anti-windup'], ['error', 'Error shape'], ['gap', 'Gap, ± %'], ['gap_gain', 'Gain inside gap'], ['scan', 'Scan interval, min']]);
    add('Set point', [['pv_tracking', 'Track PV in MAN'], ['sp_low', 'Low limit, %'], ['sp_high', 'High limit, %'], ['sp_rate', 'Ramp, %/min (0 = off)']]);
    add('Output', [['out_low', 'Low limit, %'], ['out_high', 'High limit, %'], ['out_rate', 'Rate limit, %/min (0 = off)'], ['reverse_out', 'Reverse signal (fail-open valve)']]);
    add('Alarms, % of span', [['hh', 'High high'], ['h', 'High'], ['l', 'Low'], ['ll', 'Low low'], ['dev', 'Deviation']]);
  },
  Strategy(el) {
    const s = S.strategy; el.append(h('h2', s.title), h('p', s.doc)); const f = form(el);
    const L = {ff_on: 'Feedforward on', source: 'Signal', gain: 'Gain', lead: 'Lead, min', lag: 'Lag, min', deadtime: 'Dead time, min', reference: 'Reference load, %', ratio: 'Ratio', bias: 'Bias', dynamic_reset: 'Secondary PV as reset feedback', selector: 'Selector', decouple: 'Decouplers on', split: 'Split point, %', gap: 'Gap, %', Km: 'Model gain, %/%', tau: 'Model lag, min', theta: 'Model dead time, min', predictor: 'Predictor on', lam: 'Closed-loop time constant, min', sample: 'Sample interval, min', cvs: 'Controlled variables', mvs: 'Valves used', horizon: 'Prediction samples', moves: 'Control moves', suppression1: 'Move suppression', ref_tau: 'Reference time constant, min', max_move: 'Largest move, %', load_ff: 'Use measured loads', sp3: 'PV3 set point, %', sp4: 'PV4 set point, %'};
    for (const [k, v] of Object.entries(s.params)) field(f, L[k] || k.replace(/^weight/, 'Weight, CV'), v, x => cmd('set_param', {name: k, value: x}), s.choices[k]);
    if (!Object.keys(s.params).length) el.append(h('p', 'This strategy has no settings of its own.'));
  },
  async MPC(el) {
    el.append(h('h2', 'Step responses')); el.append(h('p', S.strategy.identified ? 'Each curve is the change in a PV, in percent, for a 1 % step in one input. On the trend, long dashes are the predicted PVs and dots are what would happen with no further moves.' : 'MPC needs to know how each PV answers each input. Identify runs step tests on a private copy of the process, starting from the present state.'));
    const b = btn(S.strategy.identified ? 'Identify again' : 'Identify', async () => { b.disabled = true; b.textContent = 'Testing…'; await cmd('identify'); }, 'primary'), r = h('div', ''); r.className = 'row'; r.append(b);
    if (S.strategy.identified) r.append(btn('Advance one cycle', () => cmd('advance', {minutes: S.strategy.params.sample}, 1))); el.append(r); if (!S.strategy.identified) return;
    const R = await (await fetch('/api/responses')).json(); if (!R || tab !== 'MPC') return; const w = h('div', ''); w.className = 'cols'; el.append(w); const T = S.strategy.params.sample;
    R.forEach((cv, i) => { const d = col(w, S.pvs[i].name); plot(d, cv.map((y, j) => ({x: y.map((_, k) => k * T), y, color: ['--o1', '--o2', '--l1', '--l2'][j], label: ['MV1', 'MV2', 'LOAD1', 'LOAD2'][j]})), 'min'); });
  },
  Identify(el) {
    picker(el); const w = h('div', ''); w.className = 'cols'; el.append(w); const a = col(w, 'Fit a model to the trend');
    a.append(h('p', 'Put the controller in MAN, let it settle, step the output and wait. Any stretch of trend where the output moved will do. Keep loads steady.'));
    const r = h('div', ''); r.className = 'row'; r.innerHTML = `<label>Last <input id="win" size="5" value="${num(S.trend)}"> min</label><select id="kind" aria-label="Model type"><option value="fopdt">One lag + dead time</option><option value="sopdt">Two lags + dead time</option><option value="integrating">Integrator + dead time</option></select>`;
    r.append(btn('Fit', async () => { const m = await cmd('fit', {loop, minutes: $('#win').value, kind: $('#kind').value}, 1); if (m) { fitted = m; fitted.loop = loop; renderTab(); } }, 'primary')); a.append(r);
    if (fitted && fitted.loop === loop) { const m = fitted; a.append(h('p', `Gain ${num(m.K, 3)} ${m.kind === 'integrating' ? '%/min per %' : '%/%'}, ` + (m.tau ? `lag ${num(m.tau, 3)} min, ` : '') + (m.tau2 ? `second lag ${num(m.tau2, 3)} min, ` : '') + `dead time ${num(m.theta, 3)} min. Fit R² ${m.r2.toFixed(3)}. Needs ${m.action} action.`));
      const k = COL['pv' + (S.loops[loop].pv_index + 1)], q = trend.rows.filter(r => r[0] >= m.t[0] && r[0] <= m.t.at(-1)), n = Math.max(1, q.length / 600 | 0); plot(a, [{x: q.filter((_, i) => i % n === 0).map(r => r[0]), y: q.filter((_, i) => i % n === 0).map(r => r[k]), color: '--dim', label: 'Measured'}, {x: m.t, y: m.y, color: '--s2', label: 'Model'}], 'min');
      const b = col(w, 'Suggested tuning'); ruleTable(b, m.rules);
      if (['smith', 'imc', 'dahlin'].includes(S.strategy.key) && m.kind === 'fopdt') b.append(btn('Copy into the strategy model', async () => { for (const [n, v] of [['Km', m.K], ['tau', m.tau], ['theta', m.theta]]) await cmd('set_param', {name: n, value: v}, 1); toast('Internal model updated'); }));
      const c = col(w, 'Stability with present tuning'); c.append(btn('Calculate margins', async () => { const f = await cmd('frequency', {model: {kind: m.kind, K: m.K, tau: m.tau ?? 1, tau2: m.tau2 ?? 0, theta: m.theta}, loop}, 1); if (!f) return; c.querySelectorAll('.x').forEach(e => e.remove());
        const d = h('div', ''); d.className = 'x'; c.append(d); d.append(h('p', f.stable ? `Gain margin ${f.gm ? num(f.gm, 3) : '∞'}, phase margin ${f.pm ? f.pm.toFixed(0) + '°' : '∞'}, peak sensitivity ${num(f.ms, 3)}.` : 'Unstable with this tuning.')); const lw = f.w.map(Math.log10), ok = f.mag.map((v, i) => v > -50 && v < 60 ? i : -1).filter(i => i >= 0), P = a => ok.map(i => a[i]);
        plot(d, [{x: P(lw), y: P(f.mag), color: '--s1', label: 'Open-loop gain, dB'}], 'log₁₀ rad/min', 0); plot(d, [{x: P(lw), y: P(f.phase).map(v => Math.max(-400, v)), color: '--s3', label: 'Phase, degrees'}], 'log₁₀ rad/min', -180); })); }
    const d = col(w, 'Relay test'); d.append(h('p', 'Switches the output up and down around its present value until the loop cycles steadily, then reports ultimate gain and period. Start near steady state.'));
    const q = h('div', ''); q.className = 'row'; if (S.relay) q.append(h('span', 'Test running…'), btn('Stop', () => cmd('stop_relay'))); else { q.innerHTML = '<label>Step ± <input id="rsize" size="4" value="5"> %</label>'; q.append(btn('Start', async () => { if (await cmd('start_relay', {loop, size: $('#rsize').value})) if (!S.running) cmd('run', {on: true}); })); } d.append(q);
    if (S.result) { if (S.result.error) d.append(h('p', S.result.error)); else { d.append(h('p', `Ultimate gain ${num(S.result.Ku, 3)}, ultimate period ${num(S.result.Pu, 3)} min.`)); ruleTable(d, S.result.rules); } }
  },
  Loads(el) {
    const w = h('div', ''); w.className = 'cols'; el.append(w); S.loads.forEach((x, i) => { const f = form(col(w, 'LOAD' + (i + 1))), set = k => v => cmd('set_load', {i, [k]: v}); field(f, 'Value, %', x.base, set('value')); field(f, 'Automatic variation', x.on, set('on'));
      for (const [k, l] of [['walk', 'Random walk'], ['walk_size', 'Walk strength'], ['step', 'Random steps'], ['step_size', 'Largest step, %'], ['step_every', 'Average interval, min'], ['sine', 'Sine wave'], ['sine_size', 'Amplitude, %'], ['sine_period', 'Period, min'], ['ramp', 'Ramp'], ['ramp_rate', 'Ramp rate, %/min'], ['low', 'Low limit, %'], ['high', 'High limit, %']]) field(f, l, x.auto[k], set(k)); });
    const f = form(col(w, 'Measurement noise')); S.pvs.forEach((p, i) => field(f, p.name + ', %', p.noise, v => cmd('set_noise', {pv: i, value: v})));
  },
  Process(el) {
    const m = S.model; el.append(h('h2', m.name || 'My process'), h('p', m.description || '')); const by = Object.fromEntries(m.blocks.map(b => [b.id, b])); if (!(m.tunables || []).length) { el.append(h('p', 'Change block values on the Builder tab.')); return; }
    const f = form(el); for (const t of m.tunables) { const c = CAT.blocks[by[t.block].type]; field(f, t.label, by[t.block].params[t.param] ?? c.params[t.param], v => cmd('set_block', {block: t.block, param: t.param, value: v}), c.choices[t.param]); } el.append(h('p', 'Changes act at once on the running process.'));
  },
  Builder(el) { Builder.render(el); },
  Lessons(el) {
    const w = h('div', ''); w.style.cssText = 'display:grid;grid-template-columns:240px 1fr;gap:22px'; el.append(w); const list = h('div', ''), d = h('div', ''); list.id = 'lessonlist'; w.append(list, d);
    LESSONS.forEach((q, i) => list.append(btn(`${i + 1}. ${q.title}`, () => { lesson = i; renderTab(); }, i === lesson ? 'on' : ''))); const q = LESSONS[lesson]; if (!q) { d.append(h('p', 'Pick a lesson. Each one sets up a process for you, gives you things to try, and asks what you saw.')); return; }
    d.append(h('h2', q.title), h('p', q.goal), btn('Set up this lesson', async () => { if (!await cmd('load_model', {model: q.model, strategy: q.strategy}, 1)) return; for (const [n, a] of q.setup || []) await cmd(n, a, 1); await cmd('speed', {value: q.speed || 120}, 1); await cmd('run', {on: true}, 1); toast('Ready and running'); }, 'primary'));
    const ol = document.createElement('ol'); ol.style.marginTop = '10px'; q.steps.forEach(s => ol.append(h('li', s))); d.append(ol); for (const [a, b] of q.questions) { const e = document.createElement('details'); e.append(h('summary', a), h('p', b)); d.append(e); }
  },
  Log(el) { const t = document.createElement('table'); t.innerHTML = '<tr><th>Time, min</th><th>Event</th></tr>' + [...S.events].reverse().map(e => `<tr><td>${e[0].toFixed(2)}</td><td>${esc(e[1])}</td></tr>`).join(''); el.append(t); }
};
function plot(el, lines, xlabel, mark) {
  const W = 330, H = 210, l = 44, b = 30, t = 20, xs = lines.flatMap(q => q.x), ys = lines.flatMap(q => q.y); if (mark !== undefined) ys.push(mark); let x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys); if (y1 - y0 < 1e-9) { y0 -= 1; y1 += 1; } if (x1 === x0) x1 += 1;
  const X = v => l + (v - x0) / (x1 - x0) * (W - l - 8), Y = v => t + (1 - (v - y0) / (y1 - y0)) * (H - t - b); let s = '', lx = l;
  for (let i = 0; i <= 4; i++) { const v = y0 + (y1 - y0) * i / 4, u = x0 + (x1 - x0) * i / 4; s += `<line x1="${l}" x2="${W - 8}" y1="${Y(v)}" y2="${Y(v)}" stroke="var(--grid)"/><text x="${l - 5}" y="${Y(v) + 4}" text-anchor="end">${num(v, 3)}</text><text x="${X(u)}" y="${H - 15}" text-anchor="middle">${num(u, 3)}</text>`; }
  if (mark !== undefined) s += `<line x1="${l}" x2="${W - 8}" y1="${Y(mark)}" y2="${Y(mark)}" stroke="var(--warn)" stroke-dasharray="4 3"/>`;
  for (const q of lines) { s += `<polyline fill="none" stroke="var(${q.color})" stroke-width="1.8" points="${q.x.map((v, i) => X(v).toFixed(1) + ',' + Y(q.y[i]).toFixed(1)).join(' ')}"/><rect x="${lx}" y="6" width="10" height="4" fill="var(${q.color})"/><text x="${lx + 14}" y="12">${q.label}</text>`; lx += 26 + q.label.length * 6.4; }
  el.insertAdjacentHTML('beforeend', `<svg class="plot" viewBox="0 0 ${W} ${H}" style="font:11px system-ui;fill:var(--dim)">${s}<text x="${W - 8}" y="${H - 2}" text-anchor="end">${xlabel}</text></svg>`);
}
(async () => {
  document.documentElement.dataset.theme = localStorage.getItem('theme') || (matchMedia('(prefers-color-scheme:dark)').matches ? 'dark' : 'light');
  $('#theme').onclick = () => { const t = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark'; document.documentElement.dataset.theme = t; localStorage.setItem('theme', t); trend.draw(); };
  $('#speed').innerHTML = [[1, 'Real time'], [10, '10×'], [30, '30×'], [60, '60×'], [120, '120×'], [300, '300×'], [600, '600×'], [3000, '3000×']].map(([v, l]) => `<option value="${v}">${l}</option>`).join('');
  CAT = await (await fetch('/api/catalogue')).json(); apply(await (await fetch('/api/state')).json());
  $('#model').onchange = e => { if (e.target.value) { Builder.dirty = false; cmd('load_model', {model: e.target.value}); } }; $('#strategy').onchange = e => cmd('set_strategy', {key: e.target.value}).then(r => { if (!r) $('#strategy').value = S.strategy.key; });
  $('#run').onclick = () => cmd('run', {on: !S.running}, 1); $('#speed').onchange = e => cmd('speed', {value: e.target.value}, 1); $('#advance').onclick = () => cmd('advance', {minutes: S.trend / 10}, 1);
  $('#open').onclick = () => $('#file').click(); $('#file').onchange = async e => { const f = e.target.files[0]; e.target.value = ''; if (!f) return; let d; try { d = JSON.parse(await f.text()); } catch { return toast('That file is not JSON', 1); } if (await cmd(d.format ? 'restore' : 'load_model', d.format ? {data: d} : {model: d})) toast('Opened ' + f.name); };
  $('#span').onchange = e => { trend.span = +e.target.value; trend.draw(); }; for (const id of ['#ylow', '#yhigh']) $(id).onchange = () => { const a = +$('#ylow').value, b = +$('#yhigh').value; if (b > a) { trend.lo = a; trend.hi = b; } scale(); };
  $('#zoom').onclick = () => { trend.fit(); scale(); }; $('#full').onclick = () => { trend.lo = 0; trend.hi = 100; scale(); }; $('#freeze').onclick = e => { trend.frozen = trend.frozen === null ? trend.end() : null; e.target.classList.toggle('on', trend.frozen !== null); trend.draw(); };
  addEventListener('keydown', e => { if (e.key === ' ' && !/INPUT|SELECT|BUTTON|TEXTAREA|SUMMARY/.test(e.target.tagName)) { e.preventDefault(); $('#run').click(); } }); poll();
})();
