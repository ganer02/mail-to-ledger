// Two small canvas charts (a line with an optional band, and bars), no library. Colours follow the page's theme.
'use strict';
const Charts = (() => {
  function css(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || '#888'; }
  function setup(canvas) {
    const dpr = window.devicePixelRatio || 1;
    const w = canvas.clientWidth || 600, h = canvas.clientHeight || 220;
    canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
    const ctx = canvas.getContext('2d'); ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h); ctx.font = '12px system-ui, sans-serif';
    return {ctx, w, h};
  }
  function nice(lo, hi) {
    if (lo === hi) { lo -= 1; hi += 1; }
    const span = hi - lo, step = Math.pow(10, Math.floor(Math.log10(span / 4)));
    const s = [1, 2, 5, 10].map(m => m * step).find(x => span / x <= 6) || step * 10;
    return {lo: Math.floor(lo / s) * s, hi: Math.ceil(hi / s) * s, step: s};
  }
  // series: [{x: [..numbers], y: [..], color, label, dash}], band: {x, lo, hi} (shaded), labels: x tick text fn
  function line(canvas, series, opts = {}) {
    const {ctx, w, h} = setup(canvas);
    const pad = {l: 52, r: 12, t: 10, b: 26};
    const xs = series.flatMap(s => s.x).concat(opts.band ? opts.band.x : []);
    const ys = series.flatMap(s => s.y).concat(opts.band ? opts.band.lo.concat(opts.band.hi) : []).concat([0]);
    if (!xs.length) { ctx.fillStyle = css('--muted'); ctx.fillText('no data yet', w / 2 - 30, h / 2); return; }
    const x0 = Math.min(...xs), x1 = Math.max(...xs) || 1, yr = nice(Math.min(...ys), Math.max(...ys));
    const X = v => pad.l + (x1 === x0 ? 0.5 : (v - x0) / (x1 - x0)) * (w - pad.l - pad.r);
    const Y = v => h - pad.b - (v - yr.lo) / (yr.hi - yr.lo) * (h - pad.t - pad.b);
    ctx.strokeStyle = css('--line'); ctx.fillStyle = css('--muted'); ctx.lineWidth = 1;
    for (let v = yr.lo; v <= yr.hi + 1e-9; v += yr.step) {
      ctx.beginPath(); ctx.moveTo(pad.l, Y(v)); ctx.lineTo(w - pad.r, Y(v)); ctx.stroke();
      ctx.fillText((opts.yfmt || (a => a.toFixed(Math.abs(yr.step) < 1 ? 1 : 0)))(v), 4, Y(v) + 4);
    }
    if (opts.band && opts.band.x.length) {
      ctx.fillStyle = css('--chip'); ctx.beginPath();
      opts.band.x.forEach((v, i) => i ? ctx.lineTo(X(v), Y(opts.band.hi[i])) : ctx.moveTo(X(v), Y(opts.band.hi[i])));
      for (let i = opts.band.x.length - 1; i >= 0; i--) ctx.lineTo(X(opts.band.x[i]), Y(opts.band.lo[i]));
      ctx.closePath(); ctx.fill();
    }
    ctx.strokeStyle = css('--muted'); ctx.beginPath(); ctx.moveTo(pad.l, Y(0)); ctx.lineTo(w - pad.r, Y(0)); ctx.stroke();
    for (const s of series) {
      ctx.strokeStyle = s.color || css('--accent'); ctx.lineWidth = 2; ctx.setLineDash(s.dash || []);
      ctx.beginPath(); s.x.forEach((v, i) => i ? ctx.lineTo(X(v), Y(s.y[i])) : ctx.moveTo(X(v), Y(s.y[i]))); ctx.stroke();
      ctx.setLineDash([]);
    }
    if (opts.xlabel) { ctx.fillStyle = css('--muted'); ctx.fillText(opts.xlabel, w - pad.r - ctx.measureText(opts.xlabel).width, h - 6); }
  }
  // bars: labels [..], values [..]
  function bars(canvas, labels, values, opts = {}) {
    const {ctx, w, h} = setup(canvas);
    const pad = {l: 52, r: 8, t: 10, b: 34};
    if (!values.length) { ctx.fillStyle = css('--muted'); ctx.fillText('no data yet', w / 2 - 30, h / 2); return; }
    const yr = nice(Math.min(0, ...values), Math.max(0, ...values));
    const Y = v => h - pad.b - (v - yr.lo) / (yr.hi - yr.lo) * (h - pad.t - pad.b);
    const bw = (w - pad.l - pad.r) / values.length;
    ctx.strokeStyle = css('--line'); ctx.fillStyle = css('--muted');
    for (let v = yr.lo; v <= yr.hi + 1e-9; v += yr.step) {
      ctx.beginPath(); ctx.moveTo(pad.l, Y(v)); ctx.lineTo(w - pad.r, Y(v)); ctx.stroke();
      ctx.fillText((opts.yfmt || (a => a.toFixed(0)))(v), 4, Y(v) + 4);
    }
    values.forEach((v, i) => {
      ctx.fillStyle = v >= 0 ? (opts.pos || css('--accent')) : (opts.neg || css('--bad'));
      const y = Y(Math.max(v, 0)), y0 = Y(Math.min(v, 0));
      ctx.fillRect(pad.l + i * bw + bw * 0.15, y, bw * 0.7, Math.max(1, y0 - y));
      ctx.fillStyle = css('--muted');
      const t = String(labels[i]); const tw = ctx.measureText(t).width;
      if (tw < bw * 1.1 || values.length < 13) ctx.fillText(t, pad.l + i * bw + bw / 2 - tw / 2, h - pad.b + 16);
    });
  }
  return {line, bars};
})();
