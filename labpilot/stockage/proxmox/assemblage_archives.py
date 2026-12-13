"""Deux couvertures distinctes pour le plan de consultation et son contenu visible."""

from dataclasses import dataclass, field

from ..stockage_contrats import (
    FormatIdentifiant, ProfilCollecte, ProfilRessource, RegleChamp, RegleDiagnostic, RegleRelation,
    RegleSection, _ARCHIVE, _DESTINATION, construire_resultat_stockage,
)
from .archives import MOTIFS, Archive, Destination, empreinte
from .assemblage import _CLUSTER
from .normalisation import INACTIFS, TAUX, _absent, _connu


_DEST = "destination_sauvegarde_proxmox"
_SAUVE = "sauvegarde_proxmox"
_PLAN = "decouverte_destinations"
_GET = "contenu_sauvegardes"
_ANCRAGE = {"source": "proxmox", "equipement": _CLUSTER}
_SHA = FormatIdentifiant(r"[0-9a-f]{64}", 64, 64)
_INACTIFS = dict.fromkeys((*INACTIFS, *TAUX, "disponibilite", "etat_administratif"),
                          RegleChamp(False, {"non_demande"}))
_CODES = MOTIFS | {
    "identifiant_duplique", "identite_contradictoire", "champ_invalide", "format_absent",
    "taille_pbs_ambigue", "decouverte_incomplete", "contenu_non_interroge",
}
_PROFIL = ProfilCollecte(
    source="proxmox", equipement=FormatIdentifiant(_CLUSTER, len(_CLUSTER), len(_CLUSTER)),
    portees={"cluster"}, methodes={_PLAN, _GET}, reference_native=_SHA, observation=_SHA,
    sections={"destinations": RegleSection({_DEST}, {_PLAN}), "sauvegardes": RegleSection({_SAUVE}, {_GET})},
    types={
        _DEST: ProfilRessource(
            _SHA, {**_INACTIFS, "etat_administratif": RegleChamp(True, {"connu", "inconnu"}, {_PLAN})},
            attributs=dict.fromkeys(_DESTINATION, RegleChamp(True, {"connu", "inconnu"}, {_PLAN})),
        ),
        _SAUVE: ProfilRessource(
            _SHA, {**_INACTIFS, "relations": RegleChamp(True, {"connu"}, {_GET})},
            attributs={nom: RegleChamp(nom in ("noeud_observation", "format_archive"),
                                       {"connu", "inconnu"}, {_GET}) for nom in _ARCHIVE},
            relations={"rattache_a": RegleRelation({"declaree": {_GET}})},
        ),
    },
    diagnostics={
        **dict.fromkeys(_CODES, RegleDiagnostic("limitation", True, {"section", "ressource"})),
        "decouverte_indisponible": RegleDiagnostic("erreur", True),
        "inventaire_indisponible": RegleDiagnostic("erreur", True),
        "aucune_archive_visible": RegleDiagnostic("information", False, {"ressource"}),
    },
)
_DEMANDE = {
    "destinations": frozenset(),
    "sauvegardes": frozenset("attributs." + nom for nom, regle in _PROFIL.types[_SAUVE].attributs.items()
                              if not regle.attendu),
}


@dataclass
class Bilan:
    destinations: list[Destination] = field(default_factory=list)
    archives: list[tuple[Destination, Archive]] = field(default_factory=list)
    decouverte: set[str] = field(default_factory=set)
    contenu: set[str] = field(default_factory=set)
    rejets_destinations: int = 0
    rejets_archives: int = 0
    configurations_lues: bool = False
    reponses: int = 0


def _identite(type_, cle):
    return {**_ANCRAGE, "type_ressource": type_, "identifiant_natif": cle}


def _ressource(identite, methode, valeurs):
    origine = {**_ANCRAGE, "methode": methode}
    attributs = _PROFIL.types[identite["type_ressource"]].attributs
    return {
        "identite": identite, "capacites": {}, "occupation": {nom: _absent() for nom in TAUX},
        **{nom: _absent() for nom in _INACTIFS if nom not in TAUX},
        "attributs": {nom: _connu(valeurs[nom], origine) if valeurs.get(nom) is not None
                      else _absent("inconnu") for nom in attributs},
    }


def assembler(bilan):
    destinations, sauvegardes, diagnostics = [], [], []
    identites = {}
    for cible in bilan.destinations:
        identite = _identite(_DEST, empreinte("destination", cible.stockage))
        identites[cible.stockage] = identite
        ressource = _ressource(identite, _PLAN, {
            "stockage_archive": cible.stockage, "type_destination": cible.type_stockage,
            "destination_partagee": cible.partage, "consultations": cible.consultations,
        })
        ressource["etat_administratif"] = (_connu(cible.activation, {**_ANCRAGE, "methode": _PLAN})
                                            if cible.activation else _absent("inconnu"))
        destinations.append(ressource)
        diagnostics.extend({"section": "destinations", "ressource": identite, "code": code}
                           for code in cible.causes)
    for cible, archive in bilan.archives:
        identite = _identite(_SAUVE, archive.cle)
        ressource = _ressource(identite, _GET, archive.valeurs)
        origine = {**_ANCRAGE, "methode": _GET}
        ressource["relations"] = _connu([{
            "type": "rattache_a", "etat": "declaree", "cible": identites[cible.stockage], "provenance": origine,
        }], origine)
        sauvegardes.append(ressource)
        diagnostics.extend({"section": "sauvegardes", "ressource": identite, "code": code}
                           for code in archive.causes)

    def section(nom, lignes, disponible, rejets, causes):
        diagnostics.extend({"section": nom, "code": code} for code in causes)
        if rejets:
            diagnostics.append({"section": nom, "code": "lignes_rejetees", "nombre": rejets})
        if not disponible or (rejets and not lignes):
            code = "decouverte_indisponible" if nom == "destinations" else "inventaire_indisponible"
            diagnostics.append({"section": nom, "code": code})
            return {"etat": "indisponible", "ressources": None, "nombre_rejets": rejets, "couverture": "inconnue"}
        limitee = any(d["section"] == nom and d["code"] != "aucune_archive_visible" for d in diagnostics)
        if limitee:
            diagnostics.append({"section": nom, "code": "couverture_limitee"})
        return {"etat": "connu", "ressources": lignes, "nombre_rejets": rejets,
                "couverture": "limitee" if limitee else "complete"}

    sections = {
        "destinations": section("destinations", destinations, bilan.configurations_lues,
                                bilan.rejets_destinations, bilan.decouverte),
        "sauvegardes": section("sauvegardes", sauvegardes, bilan.reponses > 0,
                               bilan.rejets_archives, bilan.contenu),
    }
    perimetre = {**_ANCRAGE, "portee": "cluster", "visibilite": "visible_par_compte",
                 "visibilite_demandee": "visible_par_compte"}
    return construire_resultat_stockage(_PROFIL, perimetre, _DEMANDE, sections, diagnostics)
