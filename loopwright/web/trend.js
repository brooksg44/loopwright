'use strict';
// Strip-chart: PVs and set points above (percent of span), outputs and loads below.
const COL = {t:0, pv1:1, pv2:2, pv3:3, pv4:4, sp1:5, sp2:6, out1:7, out2:8, mv1:9, mv2:10, load1:11, load2:12};
const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
class Trend {
  constructor(canvas, readout) {
    this.c = canvas; this.readout = readout; this.rows = []; this.series = []; this.hidden = new Set();
    this.span = 60; this.lo = 0; this.hi = 100; this.frozen = null; this.cursor = null; this.future = null;
    canvas.addEventListener('mousemove', e => { this.cursor = e.offsetX; this.draw(); });
    canvas.addEventListener('mouseleave', () => { this.cursor = null; this.draw(); });
    new ResizeObserver(() => this.draw()).observe(canvas);
  }
  add(rows, reset) {
    if (reset) { this.rows = []; this.frozen = null; }
    for (const r of rows) this.rows.push(r);
    if (this.rows.length > 26000) this.rows.splice(0, this.rows.length - 24000);
  }
  end() { return this.frozen ?? (this.rows.length ? this.rows[this.rows.length - 1][0] : 0); }
  first(t) { let a = 0, b = this.rows.length; while (a < b) { const m = (a + b) >> 1; this.rows[m][0] < t ? a = m + 1 : b = m; } return a; }
  pct(s, v) { return s.low === undefined ? v : 100 * (v - s.low) / (s.high - s.low); }
  fit() {
    let lo = 1e9, hi = -1e9; const end = this.end();
    for (let i = this.first(end - this.span); i < this.rows.length && this.rows[i][0] <= end; i++)
      for (const s of this.series) if (s.upper && !this.hidden.has(s.key)) {
        const v = this.rows[i][COL[s.key]]; if (v !== null) { const p = this.pct(s, v); lo = Math.min(lo, p); hi = Math.max(hi, p); } }
    if (hi < lo) return;
    const pad = Math.max(1, (hi - lo) * .1); this.lo = Math.floor(lo - pad); this.hi = Math.ceil(hi + pad); this.draw();
  }
  draw() {
    const c = this.c, W = c.clientWidth, H = c.clientHeight, d = devicePixelRatio || 1; if (!W || !H) return;
    if (c.width !== Math.round(W * d) || c.height !== Math.round(H * d)) { c.width = Math.round(W * d); c.height = Math.round(H * d); }
    const g = c.getContext('2d'); g.setTransform(d, 0, 0, d, 0, 0); g.clearRect(0, 0, W, H);
    const L = 38, R = 8, gap = 14, bot = 18, h1 = Math.round((H - gap - bot - 6) * .66), y0 = 6, y2 = y0 + h1 + gap, h2 = H - bot - y2;
    const end = this.end(), ahead = this.future && this.frozen === null ? this.future.sample * (this.future.planned[0].length - 1) : 0;
    const total = this.span + Math.min(ahead, this.span * .6), t0 = end - this.span, w = W - L - R;
    const X = t => L + (t - t0) / total * w, Y1 = p => y0 + h1 * (1 - (p - this.lo) / (this.hi - this.lo)), Y2 = p => y2 + h2 * (1 - p / 100);
    g.font = '11px system-ui'; g.lineWidth = 1; g.strokeStyle = css('--grid'); g.fillStyle = css('--dim');
    const line = (a, b, x, y) => { g.beginPath(); g.moveTo(a, b); g.lineTo(x, y); g.stroke(); };
    g.textAlign = 'right'; g.textBaseline = 'middle';
    const n = h1 < 90 ? 2 : 5; for (let i = 0; i <= n; i++) { const p = this.lo + (this.hi - this.lo) * i / n; line(L, Y1(p), W - R, Y1(p)); g.fillText(+p.toFixed(1), L - 5, Y1(p)); }
    for (const p of [0, 50, 100]) { line(L, Y2(p), W - R, Y2(p)); g.fillText(p, L - 5, Y2(p)); }
    const raw = total / 8, mag = 10 ** Math.floor(Math.log10(raw)), st = [1, 2, 5, 10].map(k => k * mag).find(k => k >= raw);
    g.textAlign = 'center'; g.textBaseline = 'top';
    for (let t = Math.ceil(t0 / st) * st; t <= t0 + total; t += st) if (t >= -1e-9) { line(X(t), y0, X(t), y0 + h1); line(X(t), y2, X(t), y2 + h2); g.fillText(+t.toFixed(3), X(t), H - bot + 4); }
    const i0 = Math.max(0, this.first(t0) - 1), i1 = this.first(end + 1e-9), skip = Math.max(1, Math.floor((i1 - i0) / (w * 2)));
    g.save(); g.beginPath(); g.rect(L, 0, w, H); g.clip(); g.lineJoin = 'round';
    const plot = (n, xy) => { g.beginPath(); let up = true; for (let i = 0; i < n; i++) { const q = xy(i); if (!q) { up = true; continue; } up ? g.moveTo(...q) : g.lineTo(...q); up = false; } g.stroke(); };
    for (const s of this.series) {
      if (this.hidden.has(s.key)) continue;
      const k = COL[s.key], Y = s.upper ? p => Math.max(y0, Math.min(y0 + h1, Y1(p))) : Y2;
      g.strokeStyle = css(s.color); g.lineWidth = s.dash ? 1.3 : 1.8; g.setLineDash(s.dash || []);
      plot(Math.ceil((i1 - i0) / skip), i => { const r = this.rows[i0 + i * skip]; return r[k] === null ? null : [X(r[0]), Y(this.pct(s, r[k]))]; });
    }
    if (ahead) {
      g.setLineDash([]); g.lineWidth = 1; g.strokeStyle = css('--dim'); line(X(end), y0, X(end), y2 + h2); g.lineWidth = 1.5;
      this.future.planned.forEach((y, j) => { const s = this.series.find(s => s.key === 'pv' + (j + 1)); if (!s) return; g.strokeStyle = css(s.color);
        for (const [arr, dash] of [[this.future.free[j], [2, 4]], [y, [7, 3]]]) { g.setLineDash(dash); plot(arr.length, i => [X(end + i * this.future.sample), Y1(this.pct(s, arr[i]))]); } });
    }
    g.setLineDash([]); g.restore();
    let text = '';
    if (this.cursor !== null && this.cursor > L && i1 > i0) {
      const t = Math.min(end, t0 + (this.cursor - L) / w * total), i = Math.min(this.rows.length - 1, this.first(t)), r = this.rows[i];
      if (r) { g.lineWidth = 1; g.strokeStyle = css('--ink'); line(X(r[0]), y0, X(r[0]), y2 + h2);
        text = `t ${r[0].toFixed(2)} min   ` + this.series.filter(s => !this.hidden.has(s.key) && r[COL[s.key]] !== null).map(s => `${s.label} ${r[COL[s.key]].toFixed(2)} ${s.units}`).join('   '); }
    }
    this.readout.textContent = text || (this.frozen !== null ? 'Display frozen; the simulation is still running. Point at the trend to read values.' : 'Point at the trend to read values.');
  }
}
