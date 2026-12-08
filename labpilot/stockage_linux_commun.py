"""Identités et informations qualifiées communes au stockage Linux."""

from dataclasses import dataclass

from .stockage_contrats import RegleChamp, RegleDiagnostic


_ANCRAGE = {"source": "linux_local", "equipement": "hote_labpilot"}

_INACTIF = RegleChamp(False, frozenset({"non_demande"}))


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
