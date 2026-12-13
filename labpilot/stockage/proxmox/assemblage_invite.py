"""Profil public des emplacements déclarés dans la configuration d'un invité."""

from ..stockage_contrats import (
    FormatIdentifiant, ProfilCollecte, ProfilRessource, RegleChamp, RegleDiagnostic, RegleRelation,
    RegleSection, construire_resultat_stockage,
)
from .assemblage import _ERREURS
from .configuration_invite import analyser
from .normalisation import TAUX
from .validation import STOCKAGE, valider_configuration_invite


_METHODE = "configuration_invite"
_PORTEE = "configuration_courante"
_CAPACITE = "capacite_provisionnee_octets"
_SOURCES = {"volume_gere", "peripherique_declare", "montage_bind", "fichier_hote", "lecteur_vide"}
_ROLES = {"disque", "racine", "montage", "inutilise", "efi", "tpm", "cloud_init", "iso", "lecteur_optique"}
_INACTIFS = ("sante", "disponibilite", "etat_administratif")
_ERREURS_INVITE = _ERREURS | {"invite_non_resolu", "racine_absente"}
_REGLES = {
    **dict.fromkeys(_ERREURS_INVITE, RegleDiagnostic("erreur", True)),
    **dict.fromkeys(("taille_absente", "taille_invalide", "destination_invalide",
                     "media_incoherent", "option_dupliquee"), RegleDiagnostic("limitation", True, {"ressource"})),
}
_FORMAT_SLOT = FormatIdentifiant(r"rootfs|(?:ide|sata|scsi|virtio|efidisk|tpmstate|mp|unused)[0-9]{1,3}", 3, 12)
_TYPE = ProfilRessource(
    identifiant=_FORMAT_SLOT,
    champs={
        **dict.fromkeys((*_INACTIFS, *TAUX), RegleChamp(False, {"non_demande"})),
        "etat_natif": RegleChamp(True, {"connu", "inconnu"}, {_METHODE}),
        "relations": RegleChamp(True, {"connu", "non_applicable"}, {_METHODE},
                               non_applicable=lambda identite, _: identite["type_ressource"] != "volume_gere"),
        _CAPACITE: RegleChamp(True, {"connu", "inconnu", "non_applicable"}, {_METHODE}, {_PORTEE},
                              non_applicable=lambda _, faits: not faits["provision_applicable"]),
    },
    faits_booleens={"provision_applicable"}, etats_natifs=_ROLES,
    relations={"stockage_declare": RegleRelation({"non_resolue": {_METHODE}})},
)
_PROFIL = ProfilCollecte(
    source="proxmox", sections={"volumes": RegleSection(_SOURCES, {_METHODE})},
    types=dict.fromkeys(_SOURCES, _TYPE), methodes={_METHODE}, portees={_PORTEE},
    equipement=FormatIdentifiant(r"(?:vm|(?:qemu|lxc)/[A-Za-z0-9-]+)/[1-9][0-9]{2,8}", 6, 268),
    reference_native=STOCKAGE, observation=_FORMAT_SLOT, diagnostics=_REGLES,
)


def _vide(etat="non_demande"):
    return {"etat": etat, "valeur": None}


def _ressource(volume, origine):
    identite = {"source": "proxmox", "equipement": origine["equipement"],
                "type_ressource": volume.source, "identifiant_natif": volume.emplacement}
    capacite = _vide("inconnu" if volume.applicable else "non_applicable")
    if volume.provision is not None:
        mesure = {"ressource": identite, "nature": "logique", "portee": _PORTEE}
        capacite = {"etat": "connu", "valeur": volume.provision,
                    "provenance": {**origine, "perimetre_mesure": mesure}}
    relations = _vide("non_applicable")
    if volume.stockage is not None:
        # Seul le préfixe du volume est connu. Aucun appel de résolution du stockage.
        lien = {"type": "stockage_declare", "etat": "non_resolue", "provenance": origine,
                "cible": {"reference_native": volume.stockage}}
        relations = {"etat": "connu", "valeur": [lien], "provenance": origine}
    return {
        "identite": identite, "faits": {"provision_applicable": volume.applicable},
        "capacites": {_CAPACITE: capacite}, "occupation": {nom: _vide() for nom in TAUX},
        **{nom: _vide() for nom in _INACTIFS}, "relations": relations,
        "etat_natif": (_vide("inconnu") if volume.role is None else
                       {"etat": "connu", "valeur": volume.role, "provenance": origine}),
    }


def _section(configuration, cible, origine, diagnostics):
    volumes, rejets = analyser(configuration, cible.type_invite)
    ressources = []
    for volume in volumes:
        ressource = _ressource(volume, origine)
        ressources.append(ressource)
        diagnostics.extend({"section": "volumes", "code": code, "ressource": ressource["identite"]}
                           for code in volume.causes)
    if rejets:
        diagnostics.append({"section": "volumes", "code": "lignes_rejetees", "nombre": rejets})
    if cible.type_invite == "lxc" and "rootfs" not in configuration:
        diagnostics.append({"section": "volumes", "code": "racine_absente"})
    if diagnostics and not ressources:
        return {"etat": "indisponible", "ressources": None, "nombre_rejets": rejets, "couverture": "inconnue"}
    if diagnostics:
        diagnostics.append({"section": "volumes", "code": "couverture_limitee"})
    return {"etat": "connu", "ressources": ressources, "nombre_rejets": rejets,
            "couverture": "limitee" if diagnostics else "complete"}


def assembler_invite(vmid, cible=None, configuration=None, *, erreur=None):
    equipement = f"vm/{vmid}" if cible is None else f"{cible.type_invite}/{cible.noeud}/{vmid}"
    ancrage = {"source": "proxmox", "equipement": equipement}
    perimetre = {**ancrage, "portee": _PORTEE, "visibilite": "visible_par_compte",
                 "visibilite_demandee": "visible_par_compte"}
    diagnostics = []
    if erreur is None:
        erreur = valider_configuration_invite(configuration)
    if erreur is not None:
        code = erreur if erreur in _ERREURS_INVITE else "structure_invalide"
        diagnostics.append({"section": "volumes", "code": code})
        section = {"etat": "indisponible", "ressources": None, "nombre_rejets": 0, "couverture": "inconnue"}
    else:
        section = _section(configuration, cible, {**ancrage, "methode": _METHODE}, diagnostics)
    return construire_resultat_stockage(
        _PROFIL, perimetre, {"volumes": frozenset()}, {"volumes": section}, diagnostics,
    )
