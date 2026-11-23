"""Évaluation : MAE (KPI du slide 3), RMSE, biais, et comparaison avec les modèles naïfs.

Découpage TEMPOREL (jamais aléatoire) : train = le passé, validation = l'année d'avant le test,
test = les 12 derniers mois (une année complète : toutes les saisons y sont).
"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from airwatch.ml.baseline import predict_persistence, predict_same_as_yesterday

MODELS = {"model": "Notre modèle", "persistence": "Persistance (valeur à t)",
          "yesterday": "Pareil qu'hier (t+h-24)"}
# Seuils « épisode de pollution » en moyenne horaire (repères : OMS 24 h = 15 / 45 µg/m³)
EPISODE = {"pm25": 25.0, "pm10": 50.0}


def time_split(end: datetime, test_days: int = 365, valid_days: int = 365) -> tuple[datetime, datetime]:
    """Renvoie (début validation, début test)."""
    test_start = end - timedelta(days=test_days)
    return test_start - timedelta(days=valid_days), test_start


def mae(y_true, y_pred) -> float:
    return float(np.mean(np.abs(np.asarray(y_true) - np.asarray(y_pred))))


class Accumulator:
    """Scores calculés par morceaux : on additionne erreurs absolues, carrées et signées par
    (horizon, pays, type de station, épisode), puis on en déduit MAE / RMSE / biais. Permet d'évaluer des
    centaines de millions de prévisions sans les garder en mémoire."""

    KEYS = ("h", "country", "type_code", "episode")

    def __init__(self, pollutant: str):
        self.pollutant = pollutant
        self.parts: list[pd.DataFrame] = []

    def add(self, pairs: pd.DataFrame, pred: np.ndarray) -> None:
        df = pd.DataFrame({
            "h": pairs["h"].to_numpy(), "type_code": pairs["type_code"].to_numpy(),
            "country": pairs["country"].to_numpy() if "country" in pairs else "?",
            "episode": pairs["y"].to_numpy() >= EPISODE[self.pollutant], "n": 1,
        })
        y = pairs["y"].to_numpy()
        for k, p in (("model", pred), ("persistence", predict_persistence(pairs).to_numpy()),
                     ("yesterday", predict_same_as_yesterday(pairs).to_numpy())):
            err = p - y
            df[f"abs_{k}"], df[f"sq_{k}"], df[f"err_{k}"] = np.abs(err), err**2, err
        self.parts.append(df.groupby(list(self.KEYS), as_index=False).sum())
        if len(self.parts) > 50:   # on regroupe régulièrement pour rester léger
            self.parts = [pd.concat(self.parts).groupby(list(self.KEYS), as_index=False).sum()]

    @staticmethod
    def _scores(g: pd.DataFrame) -> dict:
        n = g["n"].sum()
        out = {"n": int(n)}
        for k in MODELS:
            out[f"mae_{k}"] = g[f"abs_{k}"].sum() / n
            out[f"rmse_{k}"] = float(np.sqrt(g[f"sq_{k}"].sum() / n))
            out[f"bias_{k}"] = g[f"err_{k}"].sum() / n
        out["gain_vs_yesterday_%"] = 100 * (1 - out["mae_model"] / out["mae_yesterday"])
        out["gain_vs_persistence_%"] = 100 * (1 - out["mae_model"] / out["mae_persistence"])
        return {k: round(float(v), 3) for k, v in out.items()}

    def report(self) -> dict:
        df = pd.concat(self.parts).groupby(list(self.KEYS), as_index=False).sum()
        types = {0: "fond", 1: "trafic", 2: "industriel"}
        ep = df[df["episode"]]
        return {
            "global": self._scores(df),
            "par_horizon": [{"h": int(h), **self._scores(g)} for h, g in df.groupby("h")],
            "par_pays": {str(c): self._scores(g) for c, g in df.groupby("country")},
            "par_type_station": {types.get(int(t), str(t)): self._scores(g) for t, g in df.groupby("type_code")},
            f"episodes_y>={EPISODE[self.pollutant]:g}": self._scores(ep) if len(ep) else {},
        }


def report(pairs: pd.DataFrame, pred: np.ndarray, pollutant: str) -> dict:
    """Scores globaux, par horizon, par pays, par type de station, et pendant les épisodes de pollution."""
    acc = Accumulator(pollutant)
    acc.add(pairs, pred)
    return acc.report()


# ---------- graphiques pour le rapport ----------
COLORS = {"model": "#2a78d6", "persistence": "#eb6834", "yesterday": "#1baf7a", "actual": "#0b0b0b"}
INK, MUTED, GRID = "#0b0b0b", "#52514e", "#e6e5e0"


def _style(ax, title: str, ylabel: str) -> None:
    ax.set_title(title, loc="left", fontsize=12, color=INK, pad=28)
    ax.set_ylabel(ylabel, color=MUTED)
    ax.tick_params(colors=MUTED, length=0)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    for s in ("top", "right", "left"):
        ax.spines[s].set_visible(False)
    ax.spines["bottom"].set_color(GRID)


def _legend(ax, ncols: int) -> None:
    """Légende au-dessus du graphique, hors de la zone des données."""
    leg = ax.legend(frameon=False, loc="lower left", bbox_to_anchor=(0, 1.0), ncols=ncols, fontsize=9,
                    borderaxespad=0.2)
    for t in leg.get_texts():
        t.set_color(MUTED)


def plot_mae_by_horizon(rep: dict, pollutant: str, path: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    hz = pd.DataFrame(rep["par_horizon"])
    fig, ax = plt.subplots(figsize=(8, 4.5), dpi=150)
    for k, label in MODELS.items():
        ax.plot(hz["h"], hz[f"mae_{k}"], color=COLORS[k], linewidth=2, label=label)
    _style(ax, f"{pollutant.upper()} — erreur moyenne selon l'horizon (test, 12 derniers mois)", "MAE (µg/m³)")
    ax.set_xlabel("horizon de prévision (heures)", color=MUTED)
    ax.set_xlim(1, 24)
    ax.set_ylim(bottom=0)
    _legend(ax, 3)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def plot_importance(names: list[str], gains: np.ndarray, pollutant: str, path: Path, top: int = 20) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    order = np.argsort(gains)[::-1][:top][::-1]
    share = 100 * gains[order] / gains.sum()
    fig, ax = plt.subplots(figsize=(7, 6), dpi=150)
    from airwatch.ml.features import LABELS

    ax.barh([LABELS.get(names[i], names[i]) for i in order], share, color=COLORS["model"], height=0.6)
    for i, v in enumerate(share):
        ax.text(v, i, f" {v:.1f} %", va="center", fontsize=8, color=MUTED)
    _style(ax, f"{pollutant.upper()} — variables les plus utiles (part du gain)", "")
    ax.grid(axis="y", visible=False)
    ax.grid(axis="x", color=GRID, linewidth=0.8)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def plot_example(df: pd.DataFrame, title: str, path: Path) -> None:
    """df : target_ts, y, model, yesterday — une station, un horizon fixe."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(10, 4), dpi=150)
    ax.plot(df["target_ts"], df["y"], color=COLORS["actual"], linewidth=2, label="Mesuré")
    ax.plot(df["target_ts"], df["model"], color=COLORS["model"], linewidth=2, label="Notre modèle")
    ax.plot(df["target_ts"], df["yesterday"], color=COLORS["yesterday"], linewidth=1.5,
            label="Pareil qu'hier")
    _style(ax, title, "µg/m³")
    ax.set_ylim(bottom=0)
    _legend(ax, 3)
    fig.autofmt_xdate()
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
