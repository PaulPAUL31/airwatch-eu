// Orchestration : polluant choisi, heure choisie, photo de la carte, panneau station, lecture.
const $ = (id) => document.getElementById(id);
const state = { pollutant: "pm25", ts: null, meta: null, selected: null, series: null, playTimer: null };
const cache = new Map();          // "pm25|ts" → photo (le passé lointain ne change pas)
let pending = null, lastFetch = 0, fetchTimer = null, timebar = null;

document.addEventListener("DOMContentLoaded", async () => {
  timebar = new TimeBar({ track: $("track"), thumb: $("thumb"), bubble: $("bubble"), ticks: $("ticks"), nowMark: $("now-mark") }, onTime);
  try {
    await MapView.init("map", openStation);
    await loadPollutant("pm25");
  } catch (e) {
    toast(`Impossible de joindre l'API (${API_URL}). Lance « uvicorn airwatch.api.main:app ». ${e.message}`);
    return;
  }
  bindControls();
});

// ---------------- polluant ----------------
async function loadPollutant(p) {
  state.pollutant = p;
  document.querySelectorAll(".segmented button").forEach((b) => b.setAttribute("aria-checked", String(b.dataset.pollutant === p)));
  const [meta, stations] = await Promise.all([Api.meta(p), Api.stations(p)]);
  state.meta = meta;
  Colors.set(meta.bands, meta.labels);
  renderLegend();
  MapView.setColorScale();
  MapView.setCountries(meta.countries);
  MapView.setStations(stations);
  const first = Date.parse(meta.first_ts), last = Date.parse(meta.last_ts);
  const future = meta.forecast ? Math.max(0, Math.round((Date.parse(meta.forecast.until) - last) / HOUR)) : 0;
  timebar.configure(Math.max(first, Date.UTC(2013, 0, 1)), last, future);
  timebar.set(state.ts ?? last);                  // garde l'heure choisie quand on change de polluant
  if (state.selected) openStation(state.selected);
}

function renderLegend() {
  $("legend").innerHTML = Colors.legendItems().map((it) =>
    `<li><span class="swatch" style="background:${it.color}"></span><b>${it.label}</b><span>${it.range}</span></li>`).join("");
}

// ---------------- temps ----------------
function onTime(ts, final) {
  state.ts = ts;
  renderClock(ts, null);
  // pendant qu'on fait glisser : une requête au plus toutes les 90 ms, et toujours la dernière position
  clearTimeout(fetchTimer);
  const wait = final ? 0 : Math.max(0, 90 - (performance.now() - lastFetch));
  fetchTimer = setTimeout(() => showSnapshot(ts, final), wait);
}

async function getSnapshot(p, ts, signal) {
  const key = `${p}|${ts}`;
  if (cache.has(key)) return cache.get(key);
  const snap = await Api.snapshot(p, new Date(ts).toISOString(), signal);
  if (state.meta && ts < Date.parse(state.meta.last_ts) - 72 * HOUR) {   // le passé récent peut encore bouger
    if (cache.size > 2000) cache.delete(cache.keys().next().value);
    cache.set(key, snap);
  }
  return snap;
}

async function showSnapshot(ts, final) {
  lastFetch = performance.now();
  pending?.abort();
  const ctrl = new AbortController();
  pending = ctrl;
  try {
    const snap = await getSnapshot(state.pollutant, ts, ctrl.signal);
    if (ts !== state.ts) return;                  // l'utilisateur a déjà bougé ailleurs
    MapView.setValues(snap.ids, snap.values);
    renderClock(ts, snap);
    if (final || state.playTimer) {
      updatePanel();
      prefetch(ts + HOUR); prefetch(ts - HOUR);
    }
  } catch (e) {
    if (e.name !== "AbortError") toast(`Erreur de chargement : ${e.message}`);
  }
}

function prefetch(ts) {
  if (ts < timebar.start || ts > timebar.end) return;
  getSnapshot(state.pollutant, ts).catch(() => {});
}

function renderClock(ts, snap) {
  const d = new Date(ts);
  $("now-time").textContent = d.toLocaleString("fr-FR", { weekday: "short", day: "numeric", month: "short",
    year: "numeric", hour: "2-digit", minute: "2-digit" });
  $("now-utc").textContent = `${d.toISOString().slice(11, 16)} UTC`;
  const badge = $("kind-badge");
  const ahead = Math.round((ts - timebar.now) / HOUR);
  badge.className = "badge" + (ahead > 0 ? " future" : "");
  badge.textContent = ahead > 0 ? `Prévision +${ahead} h` : ahead === 0 ? "Dernière mesure" : "Mesuré";
  if (!snap) return;
  if (!snap.stats.n) { badge.className = "badge empty"; badge.textContent = "Aucune mesure"; }
  $("stat-n").textContent = snap.stats.n || "—";
  const unit = (v) => (v != null ? `${v}<small> µg/m³</small>` : "—");
  $("stat-mean").innerHTML = unit(snap.stats.mean);
  $("stat-max").innerHTML = unit(snap.stats.max);
}

// ---------------- panneau station ----------------
async function openStation(id) {
  state.selected = id;
  state.series = null;
  const p = MapView.props.get(id);
  if (!p) { closePanel(); return; }
  const types = { traffic: "station trafic", background: "station de fond", industrial: "station industrielle" };
  $("panel-kicker").textContent = `${state.pollutant === "pm25" ? "PM2.5" : "PM10"} · ${types[p.station_type] ?? "station"}`;
  $("panel-title").textContent = p.name ?? id;
  $("panel-sub").textContent = [p.city, p.country, p.area].filter(Boolean).join(" · ");
  $("panel").hidden = false;
  updatePanel(true);
}

async function updatePanel(refetch = false) {
  if (!state.selected) return;
  const v = MapView.values.get(state.selected);
  $("panel-value").textContent = v == null ? "—" : v.toFixed(1);
  const chip = $("panel-chip");
  chip.textContent = v == null ? "pas de mesure" : Colors.label(v);
  chip.style.background = v == null ? "#3b4250" : Colors.color(v);
  chip.style.color = v == null || Colors.level(v) >= 4 ? "#fff" : "#0e1116";
  $("panel-when").textContent = TimeBar.format(state.ts, timebar.now);

  const s = state.series;
  const outside = !s || state.ts < s.from + 12 * HOUR || state.ts > s.to - 12 * HOUR;
  if (refetch || outside) {
    const id = state.selected, center = state.ts;
    const data = await Api.series(id, state.pollutant, new Date(center).toISOString(), 72);
    if (id !== state.selected) return;
    state.series = { ...data, from: center - 72 * HOUR, to: center + 72 * HOUR };
  }
  Chart.draw($("chart"), { measured: state.series.measured, forecast: state.series.forecast,
    cursor: state.ts, limit: state.meta.limits_24h?.who });
}

function closePanel() { state.selected = null; $("panel").hidden = true; }

// ---------------- commandes ----------------
function bindControls() {
  document.querySelectorAll(".segmented button").forEach((b) =>
    b.addEventListener("click", () => b.dataset.pollutant !== state.pollutant && loadPollutant(b.dataset.pollutant)));
  $("btn-hour-back").onclick = () => timebar.step(-1);
  $("btn-hour-fwd").onclick = () => timebar.step(1);
  $("btn-day-back").onclick = () => timebar.step(-24);
  $("btn-day-fwd").onclick = () => timebar.step(24);
  $("btn-now").onclick = () => timebar.set(timebar.now);
  $("btn-play").onclick = togglePlay;
  $("panel-close").onclick = closePanel;
  const di = $("date-input");
  di.min = new Date(timebar.start).toISOString().slice(0, 10);
  di.max = new Date(timebar.end).toISOString().slice(0, 10);
  di.addEventListener("change", () => {
    if (!di.value) return;
    const [y, m, d] = di.value.split("-").map(Number);
    timebar.set(new Date(y, m - 1, d, 12).getTime());     // midi, heure locale
  });
  document.addEventListener("keydown", (e) => {
    if (e.target.closest("input, button, .tb-track")) return;
    if (e.key === " ") { togglePlay(); e.preventDefault(); }
    else if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
      timebar.step((e.key === "ArrowLeft" ? -1 : 1) * (e.shiftKey ? 24 : 1)); e.preventDefault();
    } else if (e.key === "Escape") closePanel();
  });
}

function togglePlay() {
  const btn = $("btn-play");
  if (state.playTimer) {
    clearInterval(state.playTimer); state.playTimer = null;
    btn.classList.remove("playing"); btn.textContent = "▶"; btn.setAttribute("aria-label", "Lecture");
    return;
  }
  if (timebar.current >= timebar.end) timebar.set(timebar.now - 48 * HOUR);
  btn.classList.add("playing"); btn.textContent = "❚❚"; btn.setAttribute("aria-label", "Pause");
  state.playTimer = setInterval(() => {
    if (timebar.current >= timebar.end) return togglePlay();
    timebar.step(1);
  }, 450);
}

function toast(msg) {
  const t = $("toast");
  t.textContent = msg; t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { t.hidden = true; }, 6000);
}
