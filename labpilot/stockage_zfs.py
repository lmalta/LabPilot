"""Inventaire des pools ZFS importés visibles par le processus LabPilot."""

import re
import time
from collections import Counter, defaultdict

from . import stockage_processus
from .stockage_contrats import (
    CAPACITE_MAX,
    FormatIdentifiant,
    ProfilRessource,
    RegleChamp,
    RegleDiagnostic,
    RegleSection,
    RegleTaux,
)
from .stockage_linux_commun import _ANCRAGE, _INACTIF, _identite_locale, _information


_ARGUMENTS = ("list", "-H", "-p", "-o", "name,guid,size,alloc,free,health")
_EXECUTABLES = tuple(f"{repertoire}/zpool" for repertoire in stockage_processus._REPERTOIRES_SYSTEME)
_SECTION = "zfs_pools"
_METHODE = "zpool_list"
_METHODES = frozenset({_METHODE})
_PORTEE = "allocation_pool_zfs"
_PORTEES = frozenset({_PORTEE})
_ORIGINE = {**_ANCRAGE, "methode": _METHODE}
_CAPACITES = ("capacite_totale_octets", "capacite_utilisee_octets", "capacite_disponible_octets")
_SANTE = {
    "ONLINE": "sain", "DEGRADED": "degrade", "FAULTED": "critique",
    "OFFLINE": "hors_ligne", "REMOVED": "hors_ligne", "UNAVAIL": None,
    # État émis par zpool, sans déduire une santé ou un accès uniforme des E/S.
    "SUSPENDED": None,
}
_DISPONIBILITE = {
    "ONLINE": "accessible", "DEGRADED": "accessible", "FAULTED": "inaccessible",
    "OFFLINE": "inaccessible", "REMOVED": "inaccessible", "UNAVAIL": "inaccessible",
}
_SIGNATURE_MESURE = (_METHODE, _PORTEE, "logique")
_ATTENDU = RegleChamp(True, frozenset({"connu", "inconnu"}), _METHODES, _PORTEES)
_FACULTATIF = RegleChamp(False, frozenset({"connu", "inconnu", "non_demande"}), _METHODES, _PORTEES)
_SECTIONS = {_SECTION: RegleSection({"zfs_pool"}, _METHODES)}
_RESSOURCES = {"zfs_pool": ProfilRessource(
    FormatIdentifiant(r"0|[1-9][0-9]{0,19}", 1, 20),
    {
        **dict.fromkeys(_CAPACITES, _ATTENDU),
        **dict.fromkeys(("sante", "disponibilite", "etat_natif", "utilisation_reelle"), _FACULTATIF),
        **dict.fromkeys(("etat_administratif", "relations", "provisionnement_logique"), _INACTIF),
    },
    etats_natifs=frozenset(_SANTE),
    taux={"utilisation_reelle": (RegleTaux(
        _METHODE, _CAPACITES[0], _SIGNATURE_MESURE, _SIGNATURE_MESURE,
    ),)},
    attributs={"nom": _ATTENDU},
)}
_DEMANDE = {_SECTION: frozenset({"sante", "disponibilite", "etat_natif", "utilisation_reelle"})}
_DIAGNOSTICS = {
    **{code: RegleDiagnostic("erreur", True) for code in ("collecte_zfs_en_cours", "processus_zfs_residuel")},
    **{code: RegleDiagnostic("limitation", True) for code in ("avertissement_zpool", "identites_zfs_contradictoires")},
    **{code: RegleDiagnostic("limitation", True, {"ressource"}) for code in (
        "nom_pool_non_representable", "mesures_zfs_invalides", "capacites_zfs_incoherentes", "etat_zfs_inconnu",
    )},
}
_NOM_POOL = re.compile(r"[A-Za-z][A-Za-z0-9_.: -]{0,238}")
# Les restrictions supplémentaires de création ne s'appliquent pas aux pools existants.
_NOMS_RESERVES = frozenset({"mirror", "raidz", "draid"})


def _collecter_pools_zfs():
    """Exécute le rapport fixe en préservant la supervision commune de la famille ZFS."""
    if not stockage_processus._VERROU_ZFS.acquire(blocking=False):
        return None, "collecte_zfs_en_cours"
    try:
        if not stockage_processus._famille_disponible("zfs"):
            return None, "processus_zfs_residuel"
        stdout, stderr, retour, code = stockage_processus._executer_processus(
            "zfs", _EXECUTABLES, _ARGUMENTS, time.monotonic() + stockage_processus._DELAI,
        )
    finally:
        stockage_processus._VERROU_ZFS.release()
    if code:
        return None, code
    permission = bool(re.search(rb"(?:permission denied|operation not permitted)[.!]?[ \t]*(?:\n|$)", stderr, re.I))
    if retour != 0:
        if permission:
            return None, "permissions_insuffisantes"
        if re.search(rb"(?im)^\s*(?:zpool: )?(?:invalid|unknown|unrecognized) (?:option|property|column)\b", stderr):
            return None, "format_non_supporte"
        return None, "echec_commande"
    # Le message « no pools available » de zpool list est hors du mode -H.
    # Dans ce mode, seul un succès silencieux établit une liste vide complète.
    if stdout == b"no pools available\n" and not stderr:
        return None, "format_non_supporte"
    diagnostic = "permissions_insuffisantes" if permission else "avertissement_zpool" if stderr else None
    return stdout, diagnostic


def _entier_decimal(texte, chiffres, maximum):
    if not 1 <= len(texte) <= chiffres or not texte.isascii() or not texte.isdecimal():
        return None
    entier = int(texte)
    return entier if entier <= maximum else None


def _indexer_pools(stdout):
    lignes_par_guid = {}
    guids_par_nom = defaultdict(set)
    occurrences = Counter()
    contradictoires = set()
    rejets = 0
    for ligne in stdout.removesuffix(b"\n").split(b"\n") if stdout else ():
        try:
            colonnes = ligne.decode("utf-8").split("\t")
        except UnicodeDecodeError:
            rejets += 1
            continue
        if len(colonnes) != 6:
            rejets += 1
            continue
        nom, texte_guid, *_ = colonnes
        entier_guid = _entier_decimal(texte_guid, 20, 2**64 - 1)
        if entier_guid is None or not _NOM_POOL.fullmatch(nom) or nom in _NOMS_RESERVES:
            rejets += 1
            continue
        guid = str(entier_guid)
        occurrences[guid] += 1
        guids_par_nom[nom].add(guid)
        # La comparaison passe par le GUID canonique et les colonnes d'origine.
        donnees = colonnes[:1] + colonnes[2:]
        if guid in lignes_par_guid and lignes_par_guid[guid] != donnees:
            contradictoires.add(guid)
        lignes_par_guid[guid] = donnees
    for guids in guids_par_nom.values():
        if len(guids) > 1:
            contradictoires.update(guids)
    for guid in contradictoires:
        del lignes_par_guid[guid]
        rejets += occurrences[guid]
    return lignes_par_guid, rejets, bool(contradictoires)


def _ressource_pool(guid, colonnes):
    nom, taille, alloue, libre, etat_natif = colonnes
    identite = _identite_locale("zfs_pool", guid)
    mesure = {"ressource": identite, "portee": _PORTEE, "nature": "logique"}
    provenance = {**_ORIGINE, "perimetre_mesure": mesure, "observation": "zpool-list-1"}
    mesures = tuple(_entier_decimal(texte, 39, CAPACITE_MAX) for texte in (taille, alloue, libre))
    total, utilisee, disponible = mesures
    diagnostics = []
    if any(valeur is None and texte not in ("", "-") for valeur, texte in zip(mesures, (taille, alloue, libre))):
        diagnostics.append("mesures_zfs_invalides")
    taux = _information(None, _ORIGINE)
    if total is not None:
        incoherente = ((utilisee is not None and utilisee > total) or (disponible is not None and disponible > total)
                        or (utilisee is not None and disponible is not None and utilisee + disponible != total))
        if incoherente:
            diagnostics.append("capacites_zfs_incoherentes")
        elif utilisee is not None:
            taux = {"etat": "connu", "valeur": None, "provenance": {
                **_ORIGINE, "perimetre_mesure": mesure,
                "operandes": {
                    "numerateur": {"champ": _CAPACITES[1], "perimetre_mesure": mesure},
                    "denominateur": {"champ": _CAPACITES[0], "perimetre_mesure": mesure},
                },
            }}
    if etat_natif not in _SANTE or etat_natif == "SUSPENDED":
        diagnostics.append("etat_zfs_inconnu")
    # Certains noms natifs valides dépassent la limite descriptive du contrat.
    # Ils servent à détecter les collisions, mais ne sont pas publiés ni tronqués.
    if len(nom) > 128:
        diagnostics.append("nom_pool_non_representable")
    non_demande = {"etat": "non_demande", "valeur": None}
    return {
        "identite": identite,
        "capacites": {champ: _information(valeur, provenance) for champ, valeur in zip(_CAPACITES, mesures)},
        "attributs": {"nom": _information(nom if len(nom) <= 128 else None, _ORIGINE)},
        "sante": _information(_SANTE.get(etat_natif), _ORIGINE),
        "disponibilite": _information(_DISPONIBILITE.get(etat_natif), _ORIGINE),
        "etat_natif": _information(etat_natif if etat_natif in _SANTE else None, _ORIGINE),
        "etat_administratif": non_demande, "relations": non_demande,
        "occupation": {"utilisation_reelle": taux, "provisionnement_logique": non_demande},
    }, diagnostics


def _inventaire_pools_zfs():
    """Retourne les sections et diagnostics avant la validation du contrat commun."""
    stdout, code = _collecter_pools_zfs()
    diagnostics = [{"section": _SECTION, "code": code}] if code else []
    if stdout is None:
        return {_SECTION: {"etat": "indisponible", "ressources": None,
                           "couverture": "inconnue", "nombre_rejets": 0}}, diagnostics
    lignes, rejets, contradictoires = _indexer_pools(stdout)
    if rejets:
        diagnostics.append({"section": _SECTION, "code": "lignes_rejetees", "nombre": rejets})
    if contradictoires:
        diagnostics.append({"section": _SECTION, "code": "identites_zfs_contradictoires"})
    ressources = []
    for guid, colonnes in lignes.items():
        ressource, incidents = _ressource_pool(guid, colonnes)
        ressources.append(ressource)
        diagnostics.extend({"section": _SECTION, "code": incident, "ressource": ressource["identite"]}
                           for incident in incidents)
    couverture = "limitee" if rejets or code == "permissions_insuffisantes" else "inconnue" if code else "complete"
    if couverture == "limitee":
        diagnostics.append({"section": _SECTION, "code": "couverture_limitee"})
    etat = "connu"
    if not ressources and not rejets and code:
        etat, ressources = "inconnu", None
    return {_SECTION: {"etat": etat, "ressources": ressources, "couverture": couverture,
                       "nombre_rejets": rejets}}, diagnostics
