"""Deux profils distincts et aucune agrégation entre ressources ou nœuds."""

from ..stockage_contrats import (
    FormatIdentifiant, ProfilCollecte, ProfilRessource, RegleChamp, RegleDiagnostic, RegleSection,
    construire_resultat_stockage,
)
from .normalisation import CAPACITES, INACTIFS, TAUX, normaliser
from .validation import NOEUD, STOCKAGE


_MAX_STOCKAGES = 1024
# Le séparateur est interdit dans un nom de nœud Proxmox.
_CLUSTER = "cluster_proxmox"
_ERREURS = {
    "configuration_absente", "configuration_invalide", "ca_absente", "ca_invalide", "tls", "connexion",
    "delai_depasse", "redirection", "authentification", "permissions", "http", "json_invalide",
    "structure_invalide", "noeud_non_visible", "noeud_hors_ligne", "etat_noeud_inconnu", "limite_collecte",
}
_DIAGNOSTICS = {
    **dict.fromkeys(_ERREURS, RegleDiagnostic("erreur", True)),
    "identifiant_duplique": RegleDiagnostic("erreur", True),
    **dict.fromkeys(("champ_absent", "champ_nul", "champ_invalide", "capacites_incoherentes",
                     "activation_incoherente"), RegleDiagnostic("limitation", True, {"ressource"})),
}


def _profil(declaration):
    methode = "configuration_stockage" if declaration else "etat_stockage_noeud"
    portee = "cluster" if declaration else "stockage_noeud"
    inactif = RegleChamp(False, {"non_demande"})
    attendu = RegleChamp(True, {"connu", "inconnu"}, {methode})
    champs = dict.fromkeys((*INACTIFS, *TAUX, "disponibilite"), inactif)
    champs["etat_administratif"] = attendu
    attributs = dict.fromkeys(("type_stockage", "partage"), attendu)
    if declaration:
        attributs.update(dict.fromkeys(("noeuds_autorises", "contenus_autorises"), attendu))
    else:
        observation = RegleChamp(
            True, {"connu", "inconnu", "indisponible", "non_applicable"}, {methode}, {portee},
            non_applicable=lambda _, faits: faits.get("desactive", False),
        )
        champs.update(dict.fromkeys(("disponibilite", *CAPACITES.values()), observation))
    type_ = ProfilRessource(STOCKAGE, champs, attributs=attributs,
                            faits_booleens=set() if declaration else {"desactive"})
    return ProfilCollecte(
        source="proxmox", sections={"stockages": RegleSection({"stockage_proxmox"}, {methode})},
        types={"stockage_proxmox": type_}, methodes={methode}, portees={portee},
        equipement=FormatIdentifiant(_CLUSTER, len(_CLUSTER), len(_CLUSTER)) if declaration else NOEUD,
        reference_native=STOCKAGE, observation=STOCKAGE, diagnostics=_DIAGNOSTICS,
    )


_DECLARATION = _profil(True)
_ETAT = _profil(False)


def _inventorier(lignes, origine, declaration, diagnostics):
    uniques = {}
    doublons = set()
    for ligne in lignes:
        if type(ligne) is not dict or not STOCKAGE.accepte(ligne.get("storage")):
            continue
        identifiant = ligne["storage"]
        if identifiant in uniques:
            doublons.add(identifiant)
        else:
            uniques[identifiant] = ligne
    # Une collision ne permet de choisir ni une mesure ni une configuration.
    if doublons:
        diagnostics.append({"section": "stockages", "code": "identifiant_duplique"})
    ressources = []
    for identifiant, ligne in uniques.items():
        if identifiant in doublons:
            continue
        ressource, causes = normaliser(ligne, origine, declaration)
        ressources.append(ressource)
        diagnostics.extend({"section": "stockages", "code": code, "ressource": ressource["identite"]}
                           for code in causes)
    rejets = len(lignes) - len(ressources)
    if rejets:
        diagnostics.append({"section": "stockages", "code": "lignes_rejetees", "nombre": rejets})
    couverture = "complete"
    if rejets and not ressources:
        couverture = "inconnue"
    elif rejets or diagnostics:
        couverture = "limitee"
        diagnostics.append({"section": "stockages", "code": "couverture_limitee"})
    return {"etat": "connu", "ressources": ressources, "nombre_rejets": rejets, "couverture": couverture}


def assembler(noeud, lignes=None, *, erreur=None):
    declaration = noeud is None
    profil = _DECLARATION if declaration else _ETAT
    ancrage = {"source": profil.source, "equipement": _CLUSTER if declaration else noeud}
    perimetre = {**ancrage, "portee": next(iter(profil.portees)), "visibilite": "visible_par_compte",
                 "visibilite_demandee": "visible_par_compte"}
    diagnostics = []
    if erreur is None:
        if type(lignes) is not list:
            erreur = "structure_invalide"
        elif len(lignes) > _MAX_STOCKAGES:
            erreur = "limite_collecte"
    if erreur is not None:
        diagnostics.append({"section": "stockages", "code": erreur if erreur in _ERREURS else "structure_invalide"})
        section = {"etat": "indisponible", "ressources": None, "nombre_rejets": 0, "couverture": "inconnue"}
    else:
        origine = {**ancrage, "methode": next(iter(profil.methodes))}
        section = _inventorier(lignes, origine, declaration, diagnostics)
    return construire_resultat_stockage(
        profil, perimetre, {"stockages": frozenset()}, {"stockages": section}, diagnostics,
    )
