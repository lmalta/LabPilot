"""Contrôles communs pour les échanges JSON."""

import math


def refuser_constante(_valeur: str):
    raise ValueError("Constante JSON non conforme.")


def lire_flottant_fini(valeur: str) -> float:
    nombre = float(valeur)
    if not math.isfinite(nombre):
        raise ValueError("Nombre JSON hors plage.")
    return nombre
