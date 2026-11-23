// Appels à l'API FastAPI. Seul fichier qui connaît les URL.
// Servie par l'API elle-même (http://localhost:8000/ui/) → même origine ; sinon (nginx :8080) → :8000.
const API_URL = window.AIRWATCH_API
  || (location.pathname.startsWith("/ui") ? location.origin : `${location.protocol}//${location.hostname}:8000`);

const Api = (() => {
  async function get(path, params = {}, signal) {
    const url = new URL(API_URL + path);
    Object.entries(params).forEach(([k, v]) => v != null && url.searchParams.set(k, v));
    const r = await fetch(url, { signal });
    if (!r.ok) throw new Error(`${r.status} ${path}`);
    return r.json();
  }
  return {
    meta: (pollutant) => get("/map/meta", { pollutant }),
    stations: (pollutant) => get("/map/stations", { pollutant }),
    snapshot: (pollutant, ts, signal) => get("/map/snapshot", { pollutant, ts }, signal),
    series: (id, pollutant, center, hours = 72) =>
      get(`/map/series/${encodeURIComponent(id)}`, { pollutant, center, hours }),
  };
})();
