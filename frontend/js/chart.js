// Petit graphique SVG du panneau station : mesures (trait plein) + prévision (pointillés), fond coloré
// par niveaux de l'indice européen, curseur vertical = heure affichée sur la carte, info-bulle au survol.
const Chart = {
  draw(el, { measured, forecast, cursor, limit }) {
    const W = Math.max(260, el.clientWidth), H = 180;
    const m = { l: 34, r: 8, t: 10, b: 24 };
    const pts = (arr) => arr.map(([t, v]) => [Date.parse(t), v]);
    const meas = pts(measured), fc = pts(forecast);
    const all = [...meas, ...fc];
    if (!all.length) { el.innerHTML = `<p class="muted small">Pas de mesure autour de cette heure.</p>`; return; }

    const t0 = Math.min(...all.map((p) => p[0]), cursor), t1 = Math.max(...all.map((p) => p[0]), cursor);
    const vmax = Math.max(10, ...all.map((p) => p[1]), (limit ?? 0) * 1.1) * 1.08;
    const x = (t) => m.l + ((t - t0) / Math.max(1, t1 - t0)) * (W - m.l - m.r);
    const y = (v) => H - m.b - (v / vmax) * (H - m.t - m.b);
    const path = (arr) => arr.map(([t, v], i) => `${i ? "L" : "M"}${x(t).toFixed(1)},${y(v).toFixed(1)}`).join("");
    // coupe la ligne là où il manque des heures (> 3 h)
    const segments = (arr) => {
      const out = []; let cur = [];
      arr.forEach((p, i) => { if (i && p[0] - arr[i - 1][0] > 3 * HOUR) { out.push(cur); cur = []; } cur.push(p); });
      if (cur.length) out.push(cur);
      return out;
    };

    const bands = [0, ...Colors.bands, Infinity];
    const bandRects = EAQI_COLORS.map((c, i) => {
      const lo = bands[i], hi = Math.min(bands[i + 1], vmax);
      if (lo >= vmax) return "";
      return `<rect x="${m.l}" y="${y(hi)}" width="${W - m.l - m.r}" height="${y(lo) - y(hi)}" fill="${c}" opacity="0.10"/>`;
    }).join("");
    const yTicks = niceTicks(vmax, 4).map((v) =>
      `<text x="${m.l - 6}" y="${y(v) + 3}" text-anchor="end">${v}</text><line x1="${m.l}" x2="${W - m.r}" y1="${y(v)}" y2="${y(v)}" class="grid"/>`).join("");
    const xTicks = timeTicks(t0, t1, 4).map((t) =>
      `<text x="${x(t)}" y="${H - 6}" text-anchor="middle">${new Date(t).toLocaleString("fr-FR", { day: "numeric", month: "short", hour: "2-digit" }).replace(":00", " h")}</text>`).join("");
    const limitLine = limit ? `<line x1="${m.l}" x2="${W - m.r}" y1="${y(limit)}" y2="${y(limit)}" stroke="#ffffff" stroke-opacity="0.55" stroke-dasharray="2 3"/>
      <text x="${W - m.r}" y="${y(limit) - 4}" text-anchor="end" fill="#e9edf3" opacity="0.8">OMS 24 h : ${limit}</text>` : "";
    const fcLine = fc.length ? `<path d="${path(meas.length ? [meas[meas.length - 1], ...fc] : fc)}" fill="none" stroke="#b48cff" stroke-width="2" stroke-dasharray="5 4"/>` : "";

    el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Courbe de la station">
      <style>text{font-size:10.5px;fill:#8a93a1}.grid{stroke:#ffffff;stroke-opacity:.06}</style>
      ${bandRects}${yTicks}${xTicks}${limitLine}
      ${segments(meas).map((s) => `<path d="${path(s)}" fill="none" stroke="#e9edf3" stroke-width="2" stroke-linejoin="round"/>`).join("")}
      ${fcLine}
      <line x1="${x(cursor)}" x2="${x(cursor)}" y1="${m.t}" y2="${H - m.b}" stroke="#4ea8ff" stroke-width="1.5"/>
      <g class="hover" visibility="hidden"><line class="hx" y1="${m.t}" y2="${H - m.b}" stroke="#fff" stroke-opacity=".35"/>
        <circle class="hc" r="4" fill="#fff" stroke="#0e1116" stroke-width="2"/></g>
      <rect x="${m.l}" y="0" width="${W - m.l - m.r}" height="${H}" fill="transparent" class="hit"/>
    </svg><div class="chart-tip" hidden></div>`;

    // info-bulle : point le plus proche du curseur de la souris
    const svg = el.querySelector("svg"), tip = el.querySelector(".chart-tip"), g = el.querySelector(".hover");
    const series = [...meas.map((p) => [...p, "mesuré"]), ...fc.map((p) => [...p, "prévu"])].sort((a, b) => a[0] - b[0]);
    el.querySelector(".hit").addEventListener("pointermove", (e) => {
      const r = svg.getBoundingClientRect();
      const t = t0 + ((e.clientX - r.left) * (W / r.width) - m.l) / (W - m.l - m.r) * (t1 - t0);
      const p = series.reduce((a, b) => (Math.abs(b[0] - t) < Math.abs(a[0] - t) ? b : a));
      g.setAttribute("visibility", "visible");
      g.querySelector(".hx").setAttribute("x1", x(p[0])); g.querySelector(".hx").setAttribute("x2", x(p[0]));
      g.querySelector(".hc").setAttribute("cx", x(p[0])); g.querySelector(".hc").setAttribute("cy", y(p[1]));
      tip.hidden = false;
      tip.style.left = `${(x(p[0]) / W) * r.width}px`; tip.style.top = `${(y(p[1]) / H) * r.height}px`;
      tip.innerHTML = `<b>${p[1].toFixed(1)}</b> µg/m³ ${p[2]} · ${new Date(p[0]).toLocaleString("fr-FR", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })}`;
    });
    el.querySelector(".hit").addEventListener("pointerleave", () => { g.setAttribute("visibility", "hidden"); tip.hidden = true; });
  },
};

function niceTicks(max, n) {
  const step = [1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500].find((s) => max / s <= n) ?? 1000;
  const out = [];
  for (let v = 0; v <= max; v += step) out.push(v);
  return out;
}

function timeTicks(t0, t1, n) {
  const span = t1 - t0, step = [6, 12, 24, 48, 72, 168].map((h) => h * HOUR).find((s) => span / s <= n) ?? 336 * HOUR;
  const out = [];
  for (let t = Math.ceil(t0 / step) * step; t <= t1; t += step) out.push(t);
  return out;
}
