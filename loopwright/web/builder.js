'use strict';
// Graphical process-model editor.
const UNITS = {tau: 'min', theta: 'min', lead: 'min', lag: 'min', delay: 'min', period: 'min', rate: 'units/min', stiction: '%', backlash: '%'};
const withUnit = (type, k) => { const u = type === 'integrator' && k === 'gain' ? 'per min' : UNITS[k]; return u ? `${k}, ${u}` : k; };
const Builder = {
  spec: null, sel: null, armed: null, dirty: false, pos: {}, vals: {},
  load(spec) { this.spec = JSON.parse(JSON.stringify(spec)); this.sel = this.armed = null; this.dirty = false; this.layout(); },
  sources() { return ['MV1', 'MV2', 'LOAD1', 'LOAD2', 'DI1', 'DI2']; },
  layout() {   // columns by distance from the inputs, unless positions were saved
    const depth = {}, by = Object.fromEntries(this.spec.blocks.map(b => [b.id, b]));
    const go = (id, seen) => { if (!by[id]) return 0; if (depth[id]) return depth[id]; if (seen.has(id)) return 0; seen.add(id);
      return depth[id] = 1 + Math.max(0, ...Object.values(by[id].inputs || {}).map(s => go(s, seen))); };
    this.pos = {}; const used = {}; this.sources().forEach((s, i) => this.pos[s] = [14, 16 + i * 58]);
    for (const b of this.spec.blocks) { const d = go(b.id, new Set()), n = used[d] = (used[d] ?? -1) + 1; this.pos[b.id] = b.pos ? [...b.pos] : [14 + d * 172, 16 + n * 84]; }
  },
  ports(b) { return CAT.blocks[b.type].ports; },
  height(b) { return Math.max(48, 26 + this.ports(b).length * 14); },
  render(root) {
    if (!this.spec) this.load(S.model);
    root.innerHTML = `<div id="builder"><div style="display:flex;flex-direction:column;min-height:0"><div class="row" style="margin-bottom:8px">
      <select id="btype" aria-label="Block type"></select><button id="badd">Add block</button><button id="bnew">New model</button><button id="breload">Discard changes</button>
      <button id="bapply" class="primary">Run this model</button><span class="dim" id="bnote"></span></div><div id="net" style="flex:1"></div></div><div id="bside"></div></div>`;
    const groups = {}; for (const [n, b] of Object.entries(CAT.blocks)) (groups[b.group] ??= []).push(n);
    $('#btype').innerHTML = Object.entries(groups).map(([g, l]) => `<optgroup label="${g}">${l.map(n => `<option>${n}</option>`).join('')}</optgroup>`).join('');
    $('#badd').onclick = () => { const type = $('#btype').value; let n = 1; const base = type.replace(/[^a-z]/g, '_'); while (this.spec.blocks.some(b => b.id === base + n)) n++;
      const net = $('#net'); this.spec.blocks.push({id: base + n, type, inputs: {}, params: {}}); this.pos[base + n] = [net.scrollLeft + 200, net.scrollTop + 60]; this.sel = base + n; this.change(); };
    $('#bnew').onclick = () => { this.load({name: 'My process', description: '', dt: .02, trend: 60, mv0: [50, 50], load0: [50, 50],
      blocks: [{id: 'process', type: 'lag', inputs: {in: 'MV1'}, params: {gain: 1, tau: 5}}], pvs: [{name: 'PV', source: 'process', units: '%', low: 0, high: 100, percent: false, noise: 0}], dos: [], tunables: []}); this.change(); };
    $('#breload').onclick = () => { this.load(S.model); this.draw(); };
    $('#bapply').onclick = async () => { for (const b of this.spec.blocks) b.pos = this.pos[b.id].map(Math.round);
      const m = {...this.spec}, strat = m.setups && m.setups[S.strategy.key] ? S.strategy.key : null;
      if (await cmd('load_model', {model: m, strategy: strat})) { this.load(S.model); this.draw(); toast('Model is running from steady state'); } };
    this.draw();
  },
  change() { this.dirty = true; this.draw(); },
  draw() {
    if (!$('#net')) return;
    $('#bnote').textContent = this.dirty ? 'Edited. Not running yet.' : 'Click an output dot, then an input dot, to connect.';
    const by = Object.fromEntries(this.spec.blocks.map(b => [b.id, b])); let w = 400, h = 360, wires = '', nodes = '';
    const out = id => { const [x, y] = this.pos[id]; return [x + (by[id] ? 124 : 74), y + (by[id] ? this.height(by[id]) / 2 : 17)]; };
    for (const s of this.sources()) { const [x, y] = this.pos[s]; nodes += `<g class="node" data-id="${s}" data-src="1"><rect class="box" x="${x}" y="${y}" width="74" height="34" rx="17"/><text x="${x + 13}" y="${y + 15}">${s}</text><text class="val" data-val="${s}" x="${x + 13}" y="${y + 28}"></text><circle class="port ${this.armed === s ? 'armed' : ''}" data-out="${s}" cx="${x + 74}" cy="${y + 17}" r="5"/></g>`; }
    for (const b of this.spec.blocks) {
      const [x, y] = this.pos[b.id], H = this.height(b), pv = this.spec.pvs.findIndex(p => p.source === b.id); w = Math.max(w, x + 170); h = Math.max(h, y + H + 40);
      nodes += `<g class="node ${this.sel === b.id ? 'sel' : ''}" data-id="${esc(b.id)}"><rect class="box" x="${x}" y="${y}" width="124" height="${H}" rx="6"/><text x="${x + 24}" y="${y + 16}">${esc(b.id.slice(0, 14))}</text><text class="sub" x="${x + 24}" y="${y + 29}">${b.type}${pv >= 0 ? ` → PV${pv + 1}` : ''}</text><text class="val" data-val="${esc(b.id)}" x="${x + 24}" y="${y + 42}"></text>`;
      this.ports(b).forEach((p, i) => { const py = y + 14 + i * 14; nodes += `<circle class="port" data-in="${esc(b.id)}" data-port="${p}" cx="${x}" cy="${py}" r="5"><title>${p}</title></circle><text class="sub" x="${x + 8}" y="${py + 4}">${p.length > 2 ? p[0] : p}</text>`;
        const s = (b.inputs || {})[p]; if (s && this.pos[s]) { const [ax, ay] = out(s), m = Math.max(30, Math.abs(x - ax) / 2); wires += `<path class="wire ${this.sel === b.id || this.sel === s ? 'hot' : ''}" d="M${ax},${ay} C${ax + m},${ay} ${x - m},${py} ${x},${py}"/>`; } });
      nodes += `<circle class="port ${this.armed === b.id ? 'armed' : ''}" data-out="${esc(b.id)}" cx="${x + 124}" cy="${y + H / 2}" r="5"/></g>`; }
    $('#net').innerHTML = `<svg width="${w}" height="${h}">${wires}${nodes}</svg>`; this.showValues(); this.events(); this.side();
  },
  events() {
    const svg = $('#net svg');
    svg.onpointerdown = e => {
      const p = e.target.closest('.port');
      if (p) { if (p.dataset.out) this.armed = this.armed === p.dataset.out ? null : p.dataset.out;
        else { const b = this.spec.blocks.find(b => b.id === p.dataset.in); b.inputs ??= {}; if (this.armed) { b.inputs[p.dataset.port] = this.armed; this.armed = null; this.dirty = true; } else if (b.inputs[p.dataset.port] !== undefined) { delete b.inputs[p.dataset.port]; this.dirty = true; } this.sel = b.id; }
        return this.draw(); }
      const g = e.target.closest('.node'); if (!g) { this.sel = null; return this.draw(); }
      const id = g.dataset.id, [x, y] = this.pos[id], sx = e.clientX, sy = e.clientY; this.sel = id; this.draw(); if (g.dataset.src) return;
      const move = e => { this.pos[id] = [Math.max(0, x + e.clientX - sx), Math.max(0, y + e.clientY - sy)]; this.draw(); };
      const up = () => { removeEventListener('pointermove', move); removeEventListener('pointerup', up); }; addEventListener('pointermove', move); addEventListener('pointerup', up);
    };
  },
  showValues() { if (!this.dirty) for (const t of document.querySelectorAll('#net [data-val]')) { const v = this.vals[t.dataset.val]; t.textContent = v === undefined ? '' : num(v); } },
  side() {
    const el = $('#bside'), b = this.spec.blocks.find(b => b.id === this.sel); el.innerHTML = '';
    if (!b) {
      const m = this.spec; el.innerHTML = '<h2>Model</h2>'; const f = form(el);
      const set = (o, k, isNum) => v => { o[k] = isNum ? +v : v; this.dirty = true; $('#bnote').textContent = 'Edited. Not running yet.'; };
      field(f, 'Name', m.name, set(m, 'name')); field(f, 'Time step, min', m.dt, set(m, 'dt', 1)); field(f, 'Trend width, min', m.trend, set(m, 'trend', 1));
      m.mv0 ??= [50, 50]; m.load0 ??= [50, 50];
      for (const i of [0, 1]) field(f, `Initial MV${i + 1}, %`, m.mv0[i], set(m.mv0, i, 1)); for (const i of [0, 1]) field(f, `Initial LOAD${i + 1}, %`, m.load0[i], set(m.load0, i, 1));
      const ids = [...this.sources(), ...m.blocks.map(b => b.id)];
      m.pvs.forEach((p, i) => { el.append(h('h3', `PV${i + 1}`)); const f = form(el); field(f, 'Name', p.name, set(p, 'name')); field(f, 'Source block', p.source, v => { p.source = v; this.change(); }, ids);
        field(f, 'Units', p.units, set(p, 'units')); field(f, 'Range low', p.low, set(p, 'low', 1)); field(f, 'Range high', p.high, set(p, 'high', 1)); field(f, 'Block output is % of range', !!p.percent, set(p, 'percent')); field(f, 'Noise, %', p.noise || 0, set(p, 'noise', 1)); });
      const r = h('div', ''); r.className = 'row'; r.style.marginTop = '8px'; el.append(r);
      if (m.pvs.length < 4) r.append(btn('Add PV', () => { m.pvs.push({name: 'PV' + (m.pvs.length + 1), source: m.blocks.at(-1)?.id || 'MV1', units: '%', low: 0, high: 100, percent: false, noise: 0}); this.change(); }));
      if (m.pvs.length > 1) r.append(btn('Remove last PV', () => { m.pvs.pop(); this.change(); })); return;
    }
    const c = CAT.blocks[b.type]; el.append(h('h2', b.id), h('p', c.doc || b.type)); const f = form(el); b.params ??= {}; b.inputs ??= {};
    field(f, 'Name', b.id, v => { v = v.trim(); if (!v || v === b.id) return; if (this.pos[v]) return toast('That name is already used', 1); const old = b.id;
      for (const o of this.spec.blocks) for (const k in o.inputs || {}) if (o.inputs[k] === old) o.inputs[k] = v;
      for (const p of [...this.spec.pvs, ...(this.spec.dos || [])]) if (p.source === old) p.source = v; for (const t of this.spec.tunables || []) if (t.block === old) t.block = v;
      this.pos[v] = this.pos[old]; delete this.pos[old]; b.id = this.sel = v; this.change(); });
    for (const [k, d] of Object.entries(c.params)) field(f, withUnit(b.type, k), b.params[k] ?? d, v => { b.params[k] = typeof d === 'number' ? +v : v; this.dirty = true; $('#bnote').textContent = 'Edited. Not running yet.'; }, c.choices[k]);
    el.append(h('h3', 'Inputs')); const g = form(el), ids = ['', ...this.sources(), ...this.spec.blocks.map(b => b.id)];
    for (const p of c.ports) field(g, withUnit(b.type, p), b.inputs[p] ?? '', v => { if (v) b.inputs[p] = v; else delete b.inputs[p]; this.change(); }, ids);
    const feeds = this.spec.blocks.filter(o => Object.values(o.inputs || {}).includes(b.id)).map(o => o.id); el.append(h('p', feeds.length ? 'Feeds: ' + feeds.join(', ') : 'Feeds no other block.'));
    el.append(btn('Delete block', () => { this.spec.blocks = this.spec.blocks.filter(o => o !== b); for (const o of this.spec.blocks) for (const k in o.inputs || {}) if (o.inputs[k] === b.id) delete o.inputs[k];
      this.spec.tunables = (this.spec.tunables || []).filter(t => t.block !== b.id); this.spec.dos = (this.spec.dos || []).filter(d => d.source !== b.id); delete this.pos[b.id]; this.sel = null; this.change(); }));
  }
};
