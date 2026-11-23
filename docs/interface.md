# Interface : la carte interactive (partie 5 — frontend)

Lancer : `uvicorn airwatch.api.main:app` puis ouvrir **http://localhost:8000/** (l'API sert aussi la page).
En Docker : service `frontend` (nginx) sur http://localhost:8080, qui appelle l'API sur le port 8000.

## Ce qu'on voit
- **Carte de l'Europe** (MapLibre GL, fond CARTO Dark Matter, gratuit et sans clé) : zoom molette / pincement,
  déplacement, plein écran, échelle. Rotation désactivée pour rester lisible.
- **Pays sans données** : hachurés rouge sur gris (liste calculée depuis le data lake : un pays ajouté par
  `pipeline backfill` s'allume tout seul).
- **Pollution** : un point par station, coloré selon les 6 niveaux de l'**indice européen (EAQI)** de l'EEA,
  avec ses couleurs officielles (comme airindex.eea.europa.eu), plus un halo flou qui fait apparaître les
  « nappes » de pollution à petite échelle. Cercle gris vide = station sans mesure à cette heure.
- **PM2.5 / PM10** : bouton en haut à gauche (les seuils de couleur changent avec le polluant).
- **En-tête** : heure affichée (heure locale du navigateur + UTC), nature (« Mesuré », « Dernière mesure »,
  « Prévision +n h »), nombre de stations, moyenne et maximum à cette heure.
- **Survol d'une station** : nom, ville, valeur, niveau. **Clic** : panneau avec la courbe ±72 h autour de
  l'heure choisie (mesures en trait plein, prévision en pointillés, fond coloré par niveau, ligne OMS 24 h),
  info-bulle au survol de la courbe.

## La barre de temps : une seule barre, deux sensibilités
```
2013 ············· 2020 ···· 2024 ·· 2026 ·· −30 j · −7 j · −24 h |MAINTENANT| +6 h  +12 h  +18 h  +24 h
◄─────────────── historique mesuré (75 % de la barre) ───────────►◄──── prévision (25 %) ────►
```
- **Passé** : échelle « en puissance » (temps écoulé ∝ distance³). Près de maintenant, 1 pixel ≈ quelques
  heures ; tout à gauche, 1 pixel ≈ plusieurs jours : on traverse 13 ans d'un geste, et on reste précis
  sur les derniers jours.
- **Futur** : échelle linéaire, 24 h sur un quart de la barre (≈ 1 heure tous les 10 px) : plus lent, plus fin.
- Précision à l'heure près : boutons ◀ ▶ (± 1 h) et ⏮ ⏭ (± 1 jour), flèches du clavier (Maj = 1 jour),
  Pg↑ / Pg↓ (1 semaine), Début / Fin, champ date (saute au jour choisi, midi), bouton « Maintenant ».
- **Lecture** ▶ (ou Espace) : avance d'une heure toutes les 0,45 s (repart 48 h avant maintenant si on était
  au bout).

## Fonctionnement
- Fichiers : `frontend/index.html`, `css/style.css`, `js/api.js` (URL de l'API), `js/colors.js` (échelle EAQI),
  `js/timebar.js` (barre de temps), `js/map.js` (carte), `js/chart.js` (courbe SVG), `js/app.js` (orchestration).
  Aucune étape de compilation, aucune dépendance à installer (MapLibre est chargé depuis unpkg).
- Les stations sont chargées une fois (`/map/stations`) ; à chaque mouvement de la barre on ne demande que
  les valeurs (`/map/snapshot`, ≈ 30–60 ms côté serveur) et on met à jour l'état des points sans les redessiner.
  Pendant un glissement : une requête au plus toutes les 90 ms, la précédente est annulée ; les heures
  voisines sont préchargées (lecture fluide) ; le passé de plus de 72 h est mis en cache (navigateur + serveur).
- Frontières : `frontend/data/europe.geojson` (Natural Earth 1:50 m, domaine public, réduit à l'Europe et
  ses voisins, 450 Ko).
- Test automatique de l'interface : `python scripts/ui_smoke.py captures/` (Playwright + Chrome installé) :
  charge la carte, remonte en 2018, passe en prévision, ouvre une station, vérifie la console, prend des
  captures (bureau et mobile).

## Limites
- Les seuils EAQI de `config.py` sont à vérifier (voir la note dans le fichier).
- La couleur est appliquée à la valeur horaire ; l'EAQI officiel utilise une moyenne glissante sur 24 h pour
  les particules : la carte est donc plus « nerveuse » que celle de l'EEA.
- Le fond de carte et MapLibre viennent d'internet : sans connexion, la carte s'affiche sur fond uni.
