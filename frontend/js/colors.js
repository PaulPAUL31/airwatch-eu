// Échelle de couleurs = indice européen de qualité de l'air (EAQI) de l'Agence européenne pour
// l'environnement : mêmes 6 niveaux et mêmes couleurs que sur airindex.eea.europa.eu, pour que la
// carte se lise comme les cartes officielles. Les seuils viennent de l'API (/map/meta → config.py).
const EAQI_COLORS = ["#50f0e6", "#50ccaa", "#f0e641", "#ff5050", "#960032", "#7d2181"];

const Colors = {
  bands: [],
  labels: [],

  set(bands, labels) { this.bands = bands; this.labels = labels; },

  level(value) {
    if (value == null) return null;
    let i = 0;
    while (i < this.bands.length && value > this.bands[i]) i++;
    return i; // 0 … 5
  },
  color(value) { const l = this.level(value); return l == null ? "#6b7280" : EAQI_COLORS[l]; },
  label(value) { const l = this.level(value); return l == null ? "—" : this.labels[l]; },

  // Expression MapLibre : couleur selon la valeur (feature-state « v »)
  expression() {
    const e = ["step", ["coalesce", ["feature-state", "v"], -1], "rgba(0,0,0,0)", 0, EAQI_COLORS[0]];
    this.bands.forEach((b, i) => e.push(b + 0.0001, EAQI_COLORS[i + 1]));
    return e;
  },

  legendItems() {
    const b = this.bands;
    return EAQI_COLORS.map((c, i) => ({
      color: c, label: this.labels[i],
      range: i === 0 ? `0 – ${b[0]}` : i === b.length ? `> ${b[b.length - 1]}` : `${b[i - 1]} – ${b[i]}`,
    }));
  },
};
