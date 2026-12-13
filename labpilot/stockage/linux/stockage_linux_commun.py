"""Identités et informations qualifiées communes au stockage Linux."""

from dataclasses import dataclass

from labpilot.stockage.stockage_budget import AcquisitionInterdite
from labpilot.stockage.stockage_contrats import RegleChamp, RegleDiagnostic


_ANCRAGE = {"source": "linux_local", "equipement": "hote_labpilot"}

_INACTIF = RegleChamp(False, frozenset({"non_demande"}))


@dataclass(frozen=True)
class _InterdictionAvecCause:
    """Conserve le diagnostic initial dans les rapports à code unique."""

    cause: str


def _rapport_avec_budget(budget, lire, *args):
    """Conserver les rapports précédents si une acquisition du lot est interdite."""
    cause = None
    try:
        budget.verifier_integrite()
        donnees, cause = lire(*args, budget=budget)
        budget.verifier_integrite()
        return donnees, cause
    except AcquisitionInterdite:
        budget.signaler_violation(volume_inconnu=False)
        if cause is not None and cause != "acquisition_interdite":
            return None, _InterdictionAvecCause(cause)
        return None, "acquisition_interdite"


@dataclass(frozen=True)
class BlocObserve:
    """Indices internes issus du même inventaire lsblk."""

    maj_min: str
    kname: str | None
    type_natif: str | None
    topologie_incertaine: bool
    adosse: bool
    types_dependants: frozenset[str]


def _information(valeur, provenance):
    if valeur is None:
        return {"etat": "inconnu", "valeur": None}
    return {"etat": "connu", "valeur": valeur, "provenance": provenance}

_INACTIFS = dict.fromkeys(("sante", "disponibilite", "etat_administratif", "etat_natif"), _INACTIF)

def _identite_locale(type_, identifiant):
    return {**_ANCRAGE, "type_ressource": type_, "identifiant_natif": identifiant}


_DIAGNOSTICS_EXECUTION = {code: RegleDiagnostic("erreur", True) for code in (
    "outil_absent", "format_non_supporte", "permissions_insuffisantes", "delai_depasse",
    "sortie_trop_grande", "structure_invalide", "echec_commande",
)}
