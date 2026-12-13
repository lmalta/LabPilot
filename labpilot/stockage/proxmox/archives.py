"""Projection des archives PVE. Les volid et les métadonnées libres restent privés."""

import hashlib
import json
import re
from dataclasses import dataclass, field

from .assemblage import _CLUSTER, _ERREURS
from .normalisation import _octets
from .validation import NOEUD, STOCKAGE, indicateur, valider_attribut as valider_stockage, valider_vmid


MOTIFS = _ERREURS | {
    "activation_non_autorisee", "stockage_desactive", "configuration_incomplete",
    "aucun_noeud", "partage_indetermine", "partage_deja_consulte", "repli_epuise",
    "collecte_interrompue", "consultation_partielle", "consulte", "aucune_archive_visible", "repli_interdit",
}
_TAILLES = ("taille_rapportee_octets", "taille_approximative_octets")
_FORMATS = re.compile(r"pbs-(?:vm|ct)|tgz|(?:tar|vma)(?:\.(?:gz|lzo|zst|bz2|xz))?")
_CHAMPS = {
    "format": "format_archive", "vmid": "vmid", "ctime": "creation_unix", "subtype": "type_invite",
    "size": _TAILLES[0], "approximate-size": _TAILLES[1], "protected": "protegee",
}


@dataclass
class Destination:
    stockage: str
    type_stockage: str | None
    partage: bool | None
    activation: str | None
    consultations: dict[str, str] = field(default_factory=dict)
    causes: set[str] = field(default_factory=set)


@dataclass
class Archive:
    cle: str
    valeurs: dict
    causes: set[str]


def empreinte(*parties):
    cle = json.dumps(["proxmox", _CLUSTER, *parties], separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(cle.encode("ascii")).hexdigest()


def valider_attribut(nom, valeur):
    if nom == "stockage_archive" and STOCKAGE.accepte(valeur):
        return valeur
    if nom == "type_destination":
        return valider_stockage("type_stockage", valeur)
    if nom == "consultations" and type(valeur) is dict and len(valeur) <= 256:
        if all(NOEUD.accepte(n) and type(c) is str and c in MOTIFS for n, c in valeur.items()):
            return dict(sorted(valeur.items()))
    if nom in ("protegee", "chiffree", "destination_partagee") and type(valeur) is bool:
        return valeur
    if nom == "noeud_observation" and NOEUD.accepte(valeur):
        return valeur
    if nom == "vmid":
        valider_vmid(valeur)
        return valeur
    if nom == "creation_unix" and type(valeur) is int and 0 <= valeur < 2**53:
        return valeur
    if nom in _TAILLES:
        return str(_octets(valeur))
    if type(valeur) is str:
        if nom == "format_archive" and _FORMATS.fullmatch(valeur):
            return valeur
        if nom == "type_invite" and valeur in ("qemu", "lxc", "openvz"):
            return valeur
        if nom == "verification_pbs" and valeur in ("ok", "failed"):
            return valeur
    raise ValueError("Attribut d'archive invalide.")


def _identifiant(ligne, destination, noeud):
    if type(ligne) is not dict or ligne.get("content", "backup") != "backup":
        return None
    volid = ligne.get("volid")
    prefixe = destination.stockage + ":backup/"
    if (type(volid) is not str or not len(prefixe) < len(volid) <= 1024
            or not volid.startswith(prefixe) or not volid.isprintable()
            or "\\" in volid or any(p in ("", ".", "..") for p in volid[len(prefixe):].split("/"))):
        return None
    portee = None if destination.partage is True else noeud
    return empreinte("archive", destination.stockage, portee, volid)


def _normaliser(cle, ligne, destination, noeud):
    valeurs = {"noeud_observation": noeud}
    causes = set()
    for source, nom in _CHAMPS.items():
        if source not in ligne:
            if source == "format":
                causes.add("format_absent")
            continue
        valeur = ligne[source]
        try:
            if source == "protected":
                valeur = indicateur(valeur)
            valider_attribut(nom, valeur)
        except ValueError:
            causes.add("champ_invalide")
        else:
            valeurs[nom] = valeur

    if destination.type_stockage == "pbs" or valeurs.get("format_archive") in ("pbs-vm", "pbs-ct"):
        if valeurs.get(_TAILLES[0]) == 1:
            del valeurs[_TAILLES[0]]
            causes.add("taille_pbs_ambigue")
        if "encrypted" in ligne:
            marque = ligne["encrypted"]
            if type(marque) is str and (marque == "1" or re.fullmatch(
                r"(?:[a-fA-F0-9]{2}:){31}[a-fA-F0-9]{2}|[a-fA-F0-9]{64}", marque
            )):
                valeurs["chiffree"] = True
            else:
                causes.add("champ_invalide")
        if "verification" in ligne:
            bilan = ligne["verification"]
            try:
                etat = bilan.get("state") if type(bilan) is dict else None
                valeurs["verification_pbs"] = valider_attribut("verification_pbs", etat)
            except ValueError:
                causes.add("champ_invalide")
    return Archive(cle, valeurs, causes)


def normaliser(lignes, destination, noeud, plafond):
    uniques = {}
    conflits = set()
    causes = set()
    if len(lignes) > plafond:
        causes.add("limite_collecte")
    examinees = lignes[:plafond]
    for ligne in examinees:
        cle = _identifiant(ligne, destination, noeud)
        if cle is None:
            continue
        archive = _normaliser(cle, ligne, destination, noeud)
        if cle in uniques:
            causes.add("identifiant_duplique")
            precedente = uniques[cle]
            communs = precedente.valeurs.keys() & archive.valeurs.keys()
            if any(precedente.valeurs[k] != archive.valeurs[k] for k in communs):
                conflits.add(cle)
            else:
                # Une information absente ne contredit pas une valeur observée.
                precedente.valeurs.update(archive.valeurs)
                precedente.causes.update(archive.causes)
        else:
            uniques[cle] = archive
    if conflits:
        causes.add("identite_contradictoire")
        for cle in conflits:
            del uniques[cle]
    return list(uniques.values()), len(examinees) - len(uniques), causes
