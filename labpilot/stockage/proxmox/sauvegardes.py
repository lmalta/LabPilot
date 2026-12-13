"""Tâches vzdump déclarées, sans résolution des invités ni consultation des archives."""

import re
from collections import Counter

from labpilot.proxmox.proxmox_http import ErreurProxmox
from ..stockage_contrats import (
    FormatIdentifiant, ProfilCollecte, ProfilRessource, RegleChamp, RegleDiagnostic,
    RegleSection, construire_resultat_stockage,
)
from . import collecte
from .assemblage import _CLUSTER, _ERREURS
from .normalisation import INACTIFS, TAUX, _absent, _connu
from .validation import NOEUD, STOCKAGE, indicateur, valider_vmid


_MAX_TACHES = 256
_MAX_INVITES = 4096
_ID = FormatIdentifiant(r"[A-Za-z0-9][A-Za-z0-9_-]*", 1, 128)
_METHODE = "configuration_sauvegarde"
_TYPE = "tache_sauvegarde_proxmox"
_SECTION = "taches"
_ANCRAGE = {"source": "proxmox", "equipement": _CLUSTER}
_ORIGINE = {**_ANCRAGE, "methode": _METHODE}
_CHAMPS = {
    "node": "noeud", "storage": "stockage", "schedule": "planification",
    "next-run": "prochaine_execution_unix", "mode": "mode", "compress": "compression_sauvegarde",
    "prune-backups": "retention", "remove": "elagage", "all": "tous", "vmid": "invites",
    "exclude": "exclusions", "pool": "pool",
}
_CHOIX = {
    "mode": {"snapshot", "suspend", "stop"},
    "compression_sauvegarde": {"0", "1", "gzip", "lzo", "zstd"},
    "selection": {"toutes", "liste", "exclusions", "pool"},
}
_CONSERVATION = {"keep-last", "keep-hourly", "keep-daily", "keep-weekly", "keep-monthly", "keep-yearly"}
_PERIODES = {"minutely", "hourly", "daily", "weekly", "monthly", "yearly", "annually",
             "quarterly", "semiannually", "semi-annually"}
_JOUR = r"(?:mon|tue|wed|thu|fri|sat|sun)"
_JOURS = rf"{_JOUR}(?:\.\.{_JOUR})?(?:,{_JOUR}(?:\.\.{_JOUR})?)*"
_CALENDRIER = re.compile(rf"(?:{_JOURS}(?: +|$))?(?:[0-9*][0-9 *,:./~-]*)?", re.ASCII | re.I)
_OPTION = RegleChamp(False, {"connu", "inconnu"}, {_METHODE})
_DIAGNOSTICS = {
    **dict.fromkeys(_ERREURS | {"identifiant_duplique"}, RegleDiagnostic("erreur", True)),
    "champ_absent": RegleDiagnostic("information", False, {"champ"}),
    **dict.fromkeys(("champ_nul", "champ_invalide", "valeur_inconnue", "selection_incomplete",
                     "selection_ambigue", "retention_incomplete"), RegleDiagnostic("limitation", True, {"champ"})),
}
_PROFIL = ProfilCollecte(
    source="proxmox", sections={_SECTION: RegleSection({_TYPE}, {_METHODE})},
    types={_TYPE: ProfilRessource(
        _ID, {**dict.fromkeys((*INACTIFS, *TAUX, "disponibilite"), RegleChamp(False, {"non_demande"})),
              "etat_administratif": _OPTION},
        attributs={**dict.fromkeys(_CHAMPS.values(), _OPTION),
                   "selection": RegleChamp(True, {"connu", "inconnu"}, {_METHODE})},
    )},
    methodes={_METHODE}, portees={"cluster"}, diagnostics=_DIAGNOSTICS,
    equipement=FormatIdentifiant(_CLUSTER, len(_CLUSTER), len(_CLUSTER)),
    reference_native=_ID, observation=_ID,
)
_DEMANDE = frozenset({"etat_administratif", *("attributs." + nom for nom in _CHAMPS.values())})


def _retention(objet):
    if type(objet) is not dict or not 1 <= len(objet) <= 32:
        raise ValueError
    regles = {}
    for cle, valeur in objet.items():
        if cle == "keep-all":
            try:
                regles[cle] = indicateur(valeur)
            except ValueError:
                continue
        elif cle in _CONSERVATION:
            # Les propriétés vzdump peuvent conserver leur représentation textuelle.
            if type(valeur) is str and re.fullmatch(r"0|[1-9][0-9]{0,15}", valeur):
                valeur = int(valeur)
            if type(valeur) is int and 0 <= valeur < 2**53:
                regles[cle] = valeur
    if not regles or (regles.get("keep-all") and len(regles) > 1):
        raise ValueError
    return regles


def valider_attribut(nom, valeur):
    if nom in _CHOIX and type(valeur) is str and valeur in _CHOIX[nom]:
        return valeur
    if nom in ("tous", "elagage") and type(valeur) is bool:
        return valeur
    if nom in ("invites", "exclusions") and type(valeur) is list and 1 <= len(valeur) <= _MAX_INVITES:
        for vmid in valeur:
            valider_vmid(vmid)
        if len(set(valeur)) == len(valeur):
            return sorted(valeur)
    if nom == "prochaine_execution_unix" and type(valeur) is int and 0 <= valeur < 2**53:
        return valeur
    if nom == "retention":
        regles = _retention(valeur)
        if len(regles) == len(valeur) and type(valeur.get("keep-all", False)) is bool:
            return regles
    if (nom == "noeud" and NOEUD.accepte(valeur)) or (nom == "stockage" and STOCKAGE.accepte(valeur)):
        return valeur
    if type(valeur) is str and 1 <= len(valeur) <= 128:
        if nom == "pool" and re.fullmatch(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*", valeur):
            if all(part not in (".", "..") for part in valeur.split("/")):
                return valeur
        # Expression déclarée uniquement. Le calcul du calendrier appartient à PVE.
        if nom == "planification" and (valeur in _PERIODES or _CALENDRIER.fullmatch(valeur)):
            return valeur
    raise ValueError("Attribut de tâche invalide.")


def _convertir(nom, valeur):
    if nom in ("tous", "elagage"):
        valeur = indicateur(valeur)
    elif nom in ("invites", "exclusions"):
        if type(valeur) is not str or len(valeur) > 65536:
            raise ValueError
        elements = re.split(r"[,; \t]+", valeur.strip(" \t"))
        if len(elements) > _MAX_INVITES or not all(re.fullmatch(r"[1-9][0-9]{2,8}", v) for v in elements):
            raise ValueError
        valeur = [int(v) for v in elements]
    return valider_attribut(nom, valeur)


def _selection(ligne, attributs):
    # Une liste illisible ne doit jamais élargir la sélection à tous les invités.
    if any(cle in ligne and attributs[_CHAMPS[cle]]["etat"] != "connu"
           for cle in ("all", "vmid", "pool", "exclude")):
        return None, "selection_incomplete"
    tous = attributs["tous"]["valeur"]
    if "vmid" in ligne:
        if tous or "pool" in ligne or "exclude" in ligne:
            return None, "selection_ambigue"
        return "liste", None
    if "pool" in ligne:
        if tous or "exclude" in ligne:
            return None, "selection_ambigue"
        return "pool", None
    if "exclude" in ligne:
        # L'implicite de vzdump ne doit pas masquer un refus explicite dans le GET.
        if tous is False:
            return None, "selection_ambigue"
        return "exclusions", None
    return ("toutes", None) if tous else (None, "selection_incomplete")


def _tache(ligne, diagnostics):
    identite = {**_ANCRAGE, "type_ressource": _TYPE, "identifiant_natif": ligne["id"]}

    def signaler(champ, code):
        diagnostics.append({"section": _SECTION, "ressource": identite, "champ": champ, "code": code})

    def lire(cle, nom):
        champ = "etat_administratif" if cle == "enabled" else "attributs." + nom
        if cle not in ligne:
            signaler(champ, "champ_absent")
        elif ligne[cle] is None:
            signaler(champ, "champ_nul")
        else:
            valeur = ligne[cle]
            try:
                if cle == "enabled":
                    valeur = "active" if indicateur(valeur) else "desactive"
                elif cle == "prune-backups":
                    regles = _retention(valeur)
                    if len(regles) != len(valeur):
                        signaler(champ, "retention_incomplete")
                    valeur = regles
                else:
                    valeur = _convertir(nom, valeur)
                return _connu(valeur, _ORIGINE)
            except ValueError:
                inconnu = nom in _CHOIX and type(valeur) is str and re.fullmatch(r"[a-z0-9_-]{1,64}", valeur)
                signaler(champ, "valeur_inconnue" if inconnu else "champ_invalide")
        return _absent("inconnu")

    attributs = {nom: lire(cle, nom) for cle, nom in _CHAMPS.items()}
    selection, cause = _selection(ligne, attributs)
    if cause:
        signaler("attributs.selection", cause)
    attributs["selection"] = _absent("inconnu") if cause else _connu(selection, _ORIGINE)
    return {
        "identite": identite, "attributs": attributs, "etat_administratif": lire("enabled", "etat_administratif"),
        "capacites": {}, "occupation": {nom: _absent() for nom in TAUX},
        **{nom: _absent() for nom in (*INACTIFS, "disponibilite")},
    }


def _assembler(lignes=None, erreur=None):
    diagnostics = []
    if not erreur:
        if type(lignes) is not list:
            erreur = "structure_invalide"
        elif len(lignes) > _MAX_TACHES:
            erreur = "limite_collecte"
    if erreur:
        diagnostics.append({"section": _SECTION, "code": erreur if erreur in _ERREURS else "structure_invalide"})
        section = {"etat": "indisponible", "ressources": None, "couverture": "inconnue", "nombre_rejets": 0}
    else:
        candidats = [r for r in lignes if type(r) is dict and _ID.accepte(r.get("id"))]
        comptes = Counter(r["id"] for r in candidats)
        if any(n > 1 for n in comptes.values()):
            diagnostics.append({"section": _SECTION, "code": "identifiant_duplique"})
        ressources = [_tache(r, diagnostics) for r in candidats if comptes[r["id"]] == 1]
        rejets = len(lignes) - len(ressources)
        if rejets:
            diagnostics.append({"section": _SECTION, "code": "lignes_rejetees", "nombre": rejets})
        couverture = "complete"
        if rejets and not ressources:
            couverture = "inconnue"
        elif any(d["code"] != "champ_absent" for d in diagnostics):
            couverture = "limitee"
            diagnostics.append({"section": _SECTION, "code": "couverture_limitee"})
        section = {"etat": "connu", "ressources": ressources, "couverture": couverture, "nombre_rejets": rejets}
    perimetre = {**_ANCRAGE, "portee": "cluster", "visibilite": "visible_par_compte",
                 "visibilite_demandee": "visible_par_compte"}
    return construire_resultat_stockage(_PROFIL, perimetre, {_SECTION: _DEMANDE}, {_SECTION: section}, diagnostics)


def inventaire_taches_sauvegarde_proxmox() -> dict:
    """Inventaire des déclarations visibles, sans preuve d'exécution."""
    try:
        lignes = collecte._transport().lire_donnees("/api2/json/cluster/backup", methode="GET")
    except ErreurProxmox as erreur:
        return _assembler(erreur=erreur.code)
    return _assembler(lignes)
