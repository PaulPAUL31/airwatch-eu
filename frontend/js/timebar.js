// Barre de temps : UNE barre, deux sensibilités.
//  - à gauche de « maintenant » (NOW_POS de la largeur) : l'historique, depuis 2013. Échelle « en
//    puissance » : près de maintenant 1 pixel ≈ quelques heures, tout à gauche 1 pixel ≈ plusieurs jours.
//  - à droite : les 24 h de prévision, en échelle linéaire sur un quart de la barre (≈ 1 h tous les 10 px).
// Toujours arrondi à l'heure. Clavier : ← → (1 h), Maj + ← → (1 jour), Pg↑ Pg↓ (1 semaine), Début / Fin.
const HOUR = 3600e3;
const DAY = 24 * HOUR;

class TimeBar {
  static NOW_POS = 0.75;
  static K = 3;

  constructor({ track, thumb, bubble, ticks, nowMark }, onChange) {
    Object.assign(this, { track, thumb, bubble, ticks, nowMark, onChange });
    this.start = this.now = this.current = Date.now();
    this.futureHours = 0;
    this.#bind();
    new ResizeObserver(() => this.render()).observe(track);
  }

  configure(startMs, nowMs, futureHours) {
    this.start = TimeBar.floorHour(startMs);
    this.now = TimeBar.floorHour(nowMs);
    this.futureHours = futureHours;
    const fut = this.track.querySelector(".tb-future");
    const past = this.track.querySelector(".tb-past");
    const np = TimeBar.NOW_POS * 100;
    past.style.width = `calc(${np}% - 3px)`;
    fut.style.width = `calc(${100 - np}% - 3px)`;
    fut.style.opacity = futureHours > 0 ? 1 : 0.25;
    this.nowMark.style.left = `${np}%`;
    this.render();
  }

  static floorHour(ms) { return Math.floor(ms / HOUR) * HOUR; }
  get end() { return this.now + this.futureHours * HOUR; }
  clamp(ms) { return Math.min(this.end, Math.max(this.start, TimeBar.floorHour(ms))); }

  // position (0–1) ↔ temps
  timeAt(p) {
    const P = TimeBar.NOW_POS;
    if (p >= P) {
      const h = this.futureHours ? Math.round(((p - P) / (1 - P)) * this.futureHours) : 0;
      return this.now + h * HOUR;
    }
    const x = 1 - Math.max(0, p) / P;                  // 0 = maintenant, 1 = début
    return this.clamp(this.now - (this.now - this.start) * x ** TimeBar.K);
  }
  posOf(t) {
    const P = TimeBar.NOW_POS;
    if (t >= this.now) return this.futureHours ? P + ((t - this.now) / HOUR / this.futureHours) * (1 - P) : P;
    const x = ((this.now - t) / (this.now - this.start)) ** (1 / TimeBar.K);
    return P * (1 - x);
  }

  set(ms, final = true) {
    const t = this.clamp(ms);
    const changed = t !== this.current;
    this.current = t;
    this.render();
    if (changed || final) this.onChange(t, final);
  }
  step(hours) { this.set(this.current + hours * HOUR); }

  render() {
    const p = this.posOf(this.current);
    this.thumb.style.left = `${p * 100}%`;
    this.thumb.classList.toggle("future", this.current > this.now);
    this.bubble.textContent = TimeBar.format(this.current, this.now);
    this.track.setAttribute("aria-valuetext", TimeBar.format(this.current, this.now));
    this.#renderTicks();
  }

  #renderTicks() {
    const w = this.track.clientWidth;
    if (!w) return;
    const ticks = [];
    const y0 = new Date(this.start).getUTCFullYear() + 1;
    const y1 = new Date(this.now).getUTCFullYear();
    for (let y = y0; y <= y1; y++) ticks.push([Date.UTC(y, 0, 1), String(y)]);
    for (const [d, lbl] of [[30, "−30 j"], [7, "−7 j"], [1, "−24 h"]]) ticks.push([this.now - d * DAY, lbl]);
    for (const h of [6, 12, 18, 24]) if (h <= this.futureHours) ticks.push([this.now + h * HOUR, `+${h} h`]);
    // on ne garde que les repères assez espacés (en partant de maintenant vers le passé)
    const kept = [];
    ticks.map(([t, l]) => [this.posOf(t) * w, l, t]).sort((a, b) => b[0] - a[0]).forEach((tk) => {
      const tooClose = kept.some((k) => Math.abs(k[0] - tk[0]) < (k[2] > this.now || tk[2] > this.now ? 30 : 34));
      if (!tooClose && Math.abs(tk[0] - TimeBar.NOW_POS * w) > 22 && tk[0] > 10) kept.push(tk);
    });
    this.ticks.innerHTML = kept.map(([x, l]) => `<span style="left:${x}px">${l}</span>`).join("");
  }

  static format(ms, nowMs) {
    const d = new Date(ms);
    const s = d.toLocaleString("fr-FR", { weekday: "short", day: "numeric", month: "short", year: "numeric",
      hour: "2-digit", minute: "2-digit" });
    if (nowMs != null && ms > nowMs) return `${s} (+${Math.round((ms - nowMs) / HOUR)} h)`;
    return s;
  }

  #bind() {
    const posFromEvent = (e) => {
      const r = this.track.getBoundingClientRect();
      return Math.min(1, Math.max(0, (e.clientX - r.left) / r.width));
    };
    this.track.addEventListener("pointerdown", (e) => {
      this.track.setPointerCapture(e.pointerId);
      this.track.classList.add("dragging");
      this.set(this.timeAt(posFromEvent(e)), false);
    });
    this.track.addEventListener("pointermove", (e) => {
      if (this.track.hasPointerCapture(e.pointerId)) this.set(this.timeAt(posFromEvent(e)), false);
    });
    const up = (e) => {
      if (!this.track.hasPointerCapture(e.pointerId)) return;
      this.track.releasePointerCapture(e.pointerId);
      this.track.classList.remove("dragging");
      this.set(this.current, true);
    };
    this.track.addEventListener("pointerup", up);
    this.track.addEventListener("pointercancel", up);
    this.track.addEventListener("keydown", (e) => {
      const steps = { ArrowLeft: -1, ArrowRight: 1, PageDown: -168, PageUp: 168 };
      if (e.key in steps) { this.step(steps[e.key] * (e.shiftKey && e.key.startsWith("Arrow") ? 24 : 1)); e.preventDefault(); }
      else if (e.key === "Home") { this.set(this.start); e.preventDefault(); }
      else if (e.key === "End") { this.set(this.end); e.preventDefault(); }
    });
  }
}
