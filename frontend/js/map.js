// Carte MapLibre GL : fond CARTO Dark Matter (gratuit, sans clé), pays sans données hachurés,
// une station = un point coloré + un halo qui donne l'impression de « nappe » de pollution.
// Les valeurs changent à chaque mouvement de la barre de temps : on ne recharge pas les points, on
// met juste à jour leur « feature-state » (rapide, même avec des milliers de stations).
const BASEMAP = "https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json";
const FALLBACK_STYLE = { version: 8, sources: {}, layers: [{ id: "bg", type: "background", paint: { "background-color": "#0e1116" } }] };

const MapView = {
  map: null,
  idOf: new Map(),       // identifiant station → identifiant numérique MapLibre
  props: new Map(),      // identifiant station → propriétés (nom, ville…)
  values: new Map(),     // identifiant station → valeur affichée
  onClick: null,

  async init(container, onClick) {
    this.onClick = onClick;
    let style = BASEMAP;
    try {
      const r = await fetch(BASEMAP, { signal: AbortSignal.timeout(6000) });
      if (!r.ok) throw new Error();
      style = await r.json();
    } catch { style = FALLBACK_STYLE; }

    this.map = new maplibregl.Map({
      container, style, center: [11, 52], zoom: 3.7, minZoom: 2.5, maxZoom: 13,
      maxBounds: [[-45, 22], [65, 76]], attributionControl: { compact: true },
      dragRotate: false, pitchWithRotate: false,
    });
    this.map.touchZoomRotate.disableRotation();
    this.map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
    this.map.addControl(new maplibregl.FullscreenControl(), "top-right");
    this.map.addControl(new maplibregl.ScaleControl({ unit: "metric" }), "bottom-right");
    await new Promise((res) => this.map.on("load", res));
    this._addHatch();
    await this._addCountries();
    this._addStationLayers();
    this._bindEvents();
  },

  _firstSymbolLayer() {
    return this.map.getStyle().layers.find((l) => l.type === "symbol")?.id;
  },

  _addHatch() {
    const s = 16, c = document.createElement("canvas");
    c.width = c.height = s;
    const g = c.getContext("2d");
    g.fillStyle = "rgba(40,42,52,0.85)"; g.fillRect(0, 0, s, s);
    g.strokeStyle = "rgba(224,85,85,0.75)"; g.lineWidth = 2;
    for (const o of [-s, 0, s]) { g.beginPath(); g.moveTo(o, s); g.lineTo(o + s, 0); g.stroke(); }
    this.map.addImage("hatch", g.getImageData(0, 0, s, s), { pixelRatio: 2 });
  },

  async _addCountries() {
    const geo = await (await fetch("data/europe.geojson")).json();
    this.map.addSource("countries", { type: "geojson", data: geo });
    const before = this._firstSymbolLayer();
    this.map.addLayer({ id: "nodata", type: "fill", source: "countries", filter: ["==", ["get", "iso"], "__aucun__"],
      paint: { "fill-pattern": "hatch", "fill-opacity": 0.6 } }, before);
    this.map.addLayer({ id: "data-fill", type: "fill", source: "countries", filter: ["==", ["get", "iso"], "__aucun__"],
      paint: { "fill-color": "#ffffff", "fill-opacity": 0.025 } }, before);
    this.map.addLayer({ id: "borders", type: "line", source: "countries",
      paint: { "line-color": "#5b6472", "line-width": ["interpolate", ["linear"], ["zoom"], 3, 0.5, 8, 1.2] } }, before);
    this.map.addLayer({ id: "data-borders", type: "line", source: "countries", filter: ["==", ["get", "iso"], "__aucun__"],
      paint: { "line-color": "#c3cad5", "line-width": ["interpolate", ["linear"], ["zoom"], 3, 1, 8, 2] } }, before);
  },

  setCountries(withData) {
    const has = ["in", ["get", "iso"], ["literal", withData]];
    this.map.setFilter("nodata", ["!", has]);
    this.map.setFilter("data-fill", has);
    this.map.setFilter("data-borders", has);
  },

  _addStationLayers() {
    this.map.addSource("stations", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
    const hasV = ["==", ["typeof", ["feature-state", "v"]], "number"];
    const before = this._firstSymbolLayer();
    this.map.addLayer({ id: "st-halo", type: "circle", source: "stations", paint: {
      "circle-radius": ["interpolate", ["exponential", 1.6], ["zoom"], 3, 9, 6, 26, 9, 60, 12, 120],
      "circle-color": "rgba(0,0,0,0)", "circle-blur": 1,
      "circle-opacity": ["interpolate", ["linear"], ["zoom"], 3, ["case", hasV, 0.32, 0], 9, ["case", hasV, 0.22, 0]],
    } }, before);
    this.map.addLayer({ id: "st-missing", type: "circle", source: "stations", paint: {
      "circle-radius": ["interpolate", ["linear"], ["zoom"], 3, 1.5, 8, 3.5, 12, 5],
      "circle-color": "rgba(0,0,0,0)", "circle-stroke-color": "#6b7280", "circle-stroke-width": 1,
      "circle-stroke-opacity": ["case", hasV, 0, 0.8],
    } });
    this.map.addLayer({ id: "st-dot", type: "circle", source: "stations", paint: {
      "circle-radius": ["interpolate", ["linear"], ["zoom"], 3, 2.6, 6, 4.5, 9, 7, 12, 10],
      "circle-color": "rgba(0,0,0,0)", "circle-stroke-color": "#0b0e13",
      "circle-stroke-width": ["interpolate", ["linear"], ["zoom"], 3, 0.5, 9, 1.5],
      "circle-opacity": ["case", hasV, 1, 0], "circle-stroke-opacity": ["case", hasV, 0.9, 0],
    } });
  },

  setStations(geojson) {
    this.idOf.clear(); this.props.clear(); this.values.clear();
    geojson.features.forEach((f) => { this.idOf.set(f.properties.id, f.id); this.props.set(f.properties.id, { ...f.properties, coords: f.geometry.coordinates }); });
    this.map.getSource("stations").setData(geojson);
  },

  setColorScale() {
    const e = Colors.expression();
    this.map.setPaintProperty("st-halo", "circle-color", e);
    this.map.setPaintProperty("st-dot", "circle-color", e);
  },

  setValues(ids, values) {
    const next = new Map(ids.map((id, i) => [id, values[i]]));
    for (const id of this.values.keys()) {   // stations qui n'ont plus de valeur à cette heure
      if (!next.has(id) && this.idOf.has(id)) this.map.setFeatureState({ source: "stations", id: this.idOf.get(id) }, { v: null });
    }
    for (const [id, v] of next) {
      const fid = this.idOf.get(id);
      if (fid != null && this.values.get(id) !== v) this.map.setFeatureState({ source: "stations", id: fid }, { v });
    }
    this.values = next;
    this._refreshPopup();
  },

  popup: null,
  hovered: null,

  _popupHtml(id) {
    const p = this.props.get(id);
    const v = this.values.get(id);
    const place = [p.city, p.country].filter(Boolean).join(" · ");
    const val = v == null ? `<span class="muted">pas de mesure à cette heure</span>`
      : `<span class="popup-value">${v.toFixed(1)}</span> µg/m³ · <span style="color:${Colors.color(v)}">${Colors.label(v)}</span>`;
    return `<div class="popup-title">${p.name ?? id}</div><div class="muted">${place}</div><div>${val}</div>`;
  },

  _refreshPopup() {
    if (this.popup && this.hovered) this.popup.setHTML(this._popupHtml(this.hovered));
  },

  _bindEvents() {
    this.popup = new maplibregl.Popup({ closeButton: false, closeOnClick: false, offset: 10, maxWidth: "260px" });
    for (const layer of ["st-dot", "st-missing"]) {
      this.map.on("mousemove", layer, (e) => {
        const f = e.features[0];
        this.map.getCanvas().style.cursor = "pointer";
        this.hovered = f.properties.id;
        this.popup.setLngLat(f.geometry.coordinates).setHTML(this._popupHtml(this.hovered)).addTo(this.map);
      });
      this.map.on("mouseleave", layer, () => {
        this.map.getCanvas().style.cursor = "";
        this.hovered = null;
        this.popup.remove();
      });
      this.map.on("click", layer, (e) => this.onClick?.(e.features[0].properties.id));
    }
  },

  flyTo(id) {
    const p = this.props.get(id);
    if (p) this.map.easeTo({ center: p.coords, zoom: Math.max(this.map.getZoom(), 7), duration: 600 });
  },
};
