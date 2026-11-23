"""Test de fumée de l'interface : pilote la carte dans Chrome (console, captures d'écran, barre de temps,
clic sur une station, affichage mobile).

    pip install playwright          (utilise le Chrome déjà installé, rien d'autre à télécharger)
    uvicorn airwatch.api.main:app   (dans un autre terminal)
    python scripts/ui_smoke.py captures/
"""
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "captures")
OUT.mkdir(parents=True, exist_ok=True)
URL = "http://localhost:8000/ui/"
logs = []

with sync_playwright() as p:
    browser = p.chromium.launch(channel="chrome", headless=True,
                                args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.on("console", lambda m: logs.append(f"{m.type}: {m.text}"))
    page.on("pageerror", lambda e: logs.append(f"PAGEERROR: {e}"))
    t = time.time()
    page.goto(URL)
    page.wait_for_function("document.getElementById('stat-n').textContent !== '—'", timeout=60000)
    print(f"chargé en {time.time() - t:.1f} s ; heure : {page.inner_text('#now-time')} ; badge : {page.inner_text('#kind-badge')}"
          f" ; stations : {page.inner_text('#stat-n')}")
    page.wait_for_timeout(3000)  # tuiles du fond de carte
    page.screenshot(path=str(OUT / "s1_now.png"))

    # zoom sur l'Allemagne
    page.evaluate("MapView.map.jumpTo({center: [10.4, 51.2], zoom: 5.6})")
    page.wait_for_timeout(2500)
    page.screenshot(path=str(OUT / "s2_zoom.png"))

    # glisser la barre dans le passé (vers 2016–2018) puis dans le futur
    box = page.locator("#track").bounding_box()
    y = box["y"] + box["height"] / 2
    page.mouse.move(box["x"] + box["width"] * 0.74, y)
    page.mouse.down()
    for f in [0.6, 0.4, 0.2, 0.12]:
        page.mouse.move(box["x"] + box["width"] * f, y, steps=5)
        page.wait_for_timeout(150)
    page.mouse.up()
    page.wait_for_timeout(1500)
    print(f"passé : {page.inner_text('#now-time')} ; {page.inner_text('#kind-badge')} ; stations {page.inner_text('#stat-n')}")
    page.screenshot(path=str(OUT / "s3_past.png"))

    page.mouse.click(box["x"] + box["width"] * 0.9, y)
    page.wait_for_timeout(1500)
    print(f"futur : {page.inner_text('#now-time')} ; {page.inner_text('#kind-badge')} ; stations {page.inner_text('#stat-n')}")

    # PM10 + clic sur une station (Berlin)
    page.click("button[data-pollutant=pm10]")
    page.wait_for_timeout(2000)
    page.evaluate("openStation([...MapView.values.keys()].find(k => k.startsWith('eea:DEBE')) || [...MapView.values.keys()][0])")
    page.wait_for_timeout(2500)
    print(f"panneau : {page.inner_text('#panel-title')} | {page.inner_text('#panel-value')} | {page.inner_text('#panel-chip')}")
    page.screenshot(path=str(OUT / "s4_panel.png"))

    # survol d'une station : popup
    pt = page.evaluate("""(() => { const id = [...MapView.values.keys()][5];
        const c = MapView.props.get(id).coords; const p = MapView.map.project(c); return [p.x, p.y]; })()""")
    page.mouse.move(pt[0], pt[1])
    page.wait_for_timeout(800)
    page.screenshot(path=str(OUT / "s5_hover.png"), clip={"x": max(0, pt[0] - 220), "y": max(0, pt[1] - 160),
                                                         "width": 440, "height": 260})

    # mobile
    m = browser.new_page(viewport={"width": 400, "height": 820})
    m.goto(URL)
    m.wait_for_function("document.getElementById('now-time').textContent !== '—'", timeout=60000)
    m.wait_for_timeout(2500)
    m.screenshot(path=str(OUT / "s6_mobile.png"))
    browser.close()

print("\n".join(l for l in logs if "error" in l.lower() or "warn" in l.lower()) or "console : rien d'anormal")
