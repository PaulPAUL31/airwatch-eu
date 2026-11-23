"""Modèles naïfs : la référence que notre modèle doit battre (slide 5).

- « pareil qu'hier »    : prévision(t+h) = valeur(t+h-24)   (si absente : valeur à t)
- « persistance »       : prévision(t+h) = valeur(t)         (si absente : moyenne des 3 dernières h)
La persistance est très forte à 1–3 h, « pareil qu'hier » devient meilleure vers 24 h.
"""
import pandas as pd


def predict_same_as_yesterday(pairs: pd.DataFrame) -> pd.Series:
    return pairs["yd24"].fillna(pairs["y0"]).fillna(pairs["m3"])


def predict_persistence(pairs: pd.DataFrame) -> pd.Series:
    return pairs["y0"].fillna(pairs["m3"]).fillna(pairs["m24"])
