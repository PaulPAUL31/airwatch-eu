"""AirWatch EU — lance TOUS les calculs avec une seule commande :

    python run_all.py

1. installe ce qu'il faut (dans un dossier .venv, rien n'est installé ailleurs sur l'ordinateur) ;
2. télécharge les mesures de toute l'Europe (≈ 7 Go, gratuit, déjà présent = pas retéléchargé) ;
3. nettoie les données (data lake) et écrit un rapport de qualité ;
4. entraîne le plus gros modèle (profil « max ») pour PM2.5 et PM10 ;
5. calcule les prévisions des 24 prochaines heures ;
6. écrit le résumé dans models/RESULTATS.md.

Ça peut prendre une nuit. Si ça s'arrête (coupure, redémarrage), relancer la même commande :
ce qui est fini n'est pas refait. Le journal complet est dans le dossier logs/.

Options (facultatives) :
    python run_all.py --profile small     modèle plus léger (plus rapide)
    python run_all.py --quick             vérification express (Lettonie seulement, quelques minutes)
    python run_all.py --countries FR,DE   seulement certains pays
    python run_all.py --no-download       utiliser seulement les données déjà présentes dans data/
"""
import argparse
import hashlib
import os
import subprocess
import sys
import venv
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
PY = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def say(msg: str) -> None:
    print(f"\n>>> {msg}", flush=True)


def inside_project_venv() -> bool:
    return Path(sys.prefix).resolve() == VENV.resolve()


def install() -> None:
    """Crée .venv et installe le projet, seulement si pyproject.toml a changé depuis la dernière fois."""
    if sys.version_info < (3, 11):  # noqa: UP036 (lancé avec le Python du système, peut-être ancien)
        sys.exit(f"Python 3.11 ou plus récent est nécessaire (ici : {sys.version.split()[0]}). "
                 "Télécharger sur https://www.python.org/downloads/")
    stamp = VENV / ".installed"
    wanted = hashlib.sha256((ROOT / "pyproject.toml").read_bytes()).hexdigest()
    if PY.exists() and stamp.exists() and stamp.read_text() == wanted:
        return
    if not PY.exists():
        say("Création de l'environnement Python (.venv)…")
        venv.create(VENV, with_pip=True)
    say("Installation des bibliothèques (quelques minutes la première fois)…")
    subprocess.check_call([str(PY), "-m", "pip", "install", "--quiet", "--upgrade", "pip"])
    subprocess.check_call([str(PY), "-m", "pip", "install", "--quiet", "-e", str(ROOT)])
    stamp.write_text(wanted)


def main() -> None:
    for stream in (sys.stdout, sys.stderr):   # accents lisibles même si la sortie va dans un fichier
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    p = argparse.ArgumentParser(description="Lance tous les calculs AirWatch EU")
    p.add_argument("--profile", default="max", choices=["test", "small", "full", "max"])
    p.add_argument("--countries", help="ex. FR,DE (défaut : toute l'Europe)")
    p.add_argument("--quick", action="store_true", help="vérification express sur la Lettonie")
    p.add_argument("--no-download", action="store_true")
    a = p.parse_args()

    if not inside_project_venv():
        install()
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
        sys.exit(subprocess.call([str(PY), str(Path(__file__).resolve()), *sys.argv[1:]], env=env, cwd=ROOT))

    os.chdir(ROOT)
    profile, countries = (("test", "LV") if a.quick else (a.profile, a.countries))
    log = ROOT / "logs" / f"run_all_{datetime.now():%Y%m%d-%H%M}.log"
    say(f"Lancement : profil « {profile} », pays : {countries or 'toute l Europe'}. Journal : {log}")
    args = ["everything", "--profile", profile, "--log", str(log)]
    if countries:
        args += ["--countries", countries]
    if a.no_download:
        args.append("--no-download")
    sys.argv = ["airwatch.pipeline", *args]
    from airwatch import pipeline

    try:
        pipeline.main()
    except KeyboardInterrupt:
        say("Arrêté à la main. Relancer la même commande pour reprendre là où ça s'est arrêté.")
        sys.exit(1)
    except Exception:
        say(f"ERREUR — le détail est dans {log}. Relancer la même commande reprend là où ça s'est arrêté.")
        raise
    say("TERMINÉ ! Résultats : models/RESULTATS.md — rapporter tout le dossier models/.")


if __name__ == "__main__":
    main()
