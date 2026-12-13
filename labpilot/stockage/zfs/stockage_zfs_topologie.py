"""Topologie des vdevs visibles dans le JSON 0.1 de zpool status -j."""

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, replace

from labpilot.stockage import stockage_processus
from labpilot.commun.json_strict import lire_flottant_fini, refuser_constante
from labpilot.stockage.stockage_budget import BudgetStockage
from labpilot.stockage.stockage_contrats import FormatIdentifiant, ProfilRessource, RegleChamp, RegleDiagnostic, RegleRelation, RegleSection
from labpilot.stockage.linux.stockage_linux_commun import _ANCRAGE, _INACTIF, _identite_locale, _information
from .stockage_zfs import (
    _GUID,
    _LIEN_POOL,
    _entier_decimal,
    _guid_canonique_valide,
    _nom_pool_valide,
    _relation_pool,
)


_ARGUMENTS = ("status", "-j")
_EXECUTABLES = tuple(f"{repertoire}/zpool" for repertoire in stockage_processus._REPERTOIRES_SYSTEME)
_SECTION = "zfs_vdevs"
_TYPE = "zfs_vdev"
_METHODE = "zpool_status_json"
_METHODES = frozenset({_METHODE})
_PORTEES = frozenset()
_ORIGINE = {**_ANCRAGE, "methode": _METHODE}
_PROFONDEUR_MAX = 16
_CLASSES = {"logs": "log", "l2cache": "cache", "spares": "spare", "special": "special", "dedup": "dedup"}
_CLASSES_NATIVES = {"normal": "data", "l2cache": "cache", "log": "log",
                    "spare": "spare", "special": "special", "dedup": "dedup"}
_GROUPES = {"mirror", "raidz", "draid", "replacing", "spare"}
_FEUILLES = {"disk", "file", "dspare", "missing"}
# fill_vdev_info utilise vdev_state_str, sans la conversion textuelle de CANT_OPEN en UNAVAIL.
_ETATS = {
    "ONLINE": ("sain", "accessible"),
    "DEGRADED": ("degrade", "accessible"),
    "FAULTED": ("critique", "inaccessible"),
    "OFFLINE": ("hors_ligne", "inaccessible"),
    "REMOVED": ("hors_ligne", "inaccessible"),
    "CLOSED": (None, "inaccessible"),
    "CANT_OPEN": (None, "inaccessible"),
    "AVAIL": (None, "accessible"),
    "INUSE": (None, None),
    "UNKNOWN": (None, None),
}
_ATTENDU = RegleChamp(True, {"connu", "inconnu"}, _METHODES)
_OBSERVE = RegleChamp(False, {"connu", "inconnu", "non_demande"}, _METHODES)
_NON_DEMANDE = {"etat": "non_demande", "valeur": None}
_PARENT = "parent_vdev"
_BLOC = "bloc_sous_jacent"
_PREUVE = "imbrication_zpool_status"


def _identifiant_vdev_valide(identifiant):
    pool, _, vdev = identifiant.partition(":")
    return all(guid != "0" and _guid_canonique_valide(guid) for guid in (pool, vdev))


_FORMAT_VDEV = FormatIdentifiant(r"[1-9][0-9]{0,19}:[1-9][0-9]{0,19}", 3, 41, _identifiant_vdev_valide)
_SECTIONS = {_SECTION: RegleSection({_TYPE}, _METHODES)}
_RESSOURCES = {_TYPE: ProfilRessource(
    _FORMAT_VDEV,
    {
        **dict.fromkeys(("sante", "disponibilite", "etat_natif"), _OBSERVE),
        **dict.fromkeys(("etat_administratif", "utilisation_reelle", "provisionnement_logique"), _INACTIF),
        "relations": _ATTENDU,
    },
    etats_natifs=set(_ETATS),
    relations={
        _PARENT: RegleRelation(
            {"confirmee": _METHODES, "non_resolue": _METHODES}, {_METHODE: {_PREUVE}}, exige_resolution=True,
            references_natives={(_ANCRAGE["source"], _TYPE): _FORMAT_VDEV},
        ),
        _LIEN_POOL: _relation_pool(_METHODES, _GUID),
        _BLOC: RegleRelation(
            {"non_resolue": _METHODES},
            references_natives={(_ANCRAGE["source"], None): _FORMAT_VDEV},
        ),
    },
    attributs={"genre_bloc": _ATTENDU},
)}
_DEMANDE = {_SECTION: frozenset({"sante", "disponibilite", "etat_natif"})}
_DIAGNOSTICS = {
    **{code: RegleDiagnostic("erreur", True) for code in ("collecte_zfs_en_cours", "processus_zfs_residuel")},
    **{code: RegleDiagnostic("limitation", True) for code in (
        "avertissement_zpool_status", "identites_vdevs_contradictoires",
    )},
    "etat_vdev_inconnu": RegleDiagnostic("limitation", True, {"ressource"}),
    "classification_vdev_inconnue": RegleDiagnostic("limitation", True, {"ressource"}),
}


@dataclass(frozen=True)
class _Vdev:
    nom: str
    genre: str | None
    classe: str | None
    etat: str | None
    parent: str | None
    chemin: str | None
    utilise_par_autre_pool: bool
    sous_remplacement: bool
    reserve: bool


def _collecter_topologie_zfs(*, budget: BudgetStockage | None = None):
    return stockage_processus._collecter_zfs(_collecter_sous_verrou, budget=budget)


def _collecter_sous_verrou(*, budget: BudgetStockage | None = None):
    stdout, stderr, retour, code = stockage_processus._executer_zfs_sous_verrou(
        _EXECUTABLES, _ARGUMENTS, budget=budget,
    )
    if code:
        return None, code
    permission = re.search(rb"(?:permission denied|operation not permitted)[.!]?[ \t]*(?:\n|$)", stderr, re.I)
    if retour != 0:
        if permission:
            return None, "permissions_insuffisantes"
        if re.search(rb"(?im)^[ \t]*(?:zpool: )?(?:invalid|illegal|unknown|unrecognized) option\b", stderr):
            return None, "format_non_supporte"
        return None, "echec_commande"
    diagnostic = "permissions_insuffisantes" if permission else "avertissement_zpool_status" if stderr else None
    return stdout, diagnostic


def _lire_pools(stdout):
    try:
        document = json.loads(
            stdout.decode("utf-8"), object_pairs_hook=stockage_processus._objet_json,
            parse_constant=refuser_constante, parse_float=lire_flottant_fini,
        )
    except (ValueError, RecursionError):
        return None, "structure_invalide"
    if type(document) is not dict or document.keys() != {"output_version", "pools"}:
        return None, "structure_invalide"
    version, pools = document["output_version"], document["pools"]
    if (type(version) is not dict or version.keys() != {"command", "vers_major", "vers_minor"}
            or version["command"] != "zpool status" or type(version["vers_major"]) is not int
            or type(version["vers_minor"]) is not int or type(pools) is not dict):
        return None, "structure_invalide"
    if (version["vers_major"], version["vers_minor"]) != (0, 1):
        return None, "format_non_supporte"
    return pools, None


def _guid(valeur):
    # La commande fixe, sans --json-int, émet les GUID sous forme de chaînes.
    entier = _entier_decimal(valeur, 20, 2**64 - 1) if type(valeur) is str else None
    return str(entier) if entier else None


def _indexer_vdevs(pools):
    occurrences = defaultdict(list)
    guids_pools = Counter()
    identites_pools = set()
    identites_rejetees = set()
    rejets = 0

    def parcourir(noeuds, pool, classe, parent=None, profondeur=1, remplacement=False):
        nonlocal rejets
        if type(noeuds) is not dict or profondeur > _PROFONDEUR_MAX:
            rejets += 1
            return
        for nom, noeud in noeuds.items():
            if type(noeud) is not dict or not nom or noeud.get("name") != nom or "parent" in noeud:
                rejets += 1
                continue
            guid = _guid(noeud.get("guid"))
            genre, classe_native, etat = (noeud.get(cle) for cle in ("vdev_type", "class", "state"))
            if not guid or not genre or genre == "root" or any(
                cle in noeud and type(noeud[cle]) is not str for cle in ("vdev_type", "class", "state", "path", "used_by")
            ):
                rejets += 1
                continue
            classe_explicite = _CLASSES_NATIVES.get(classe_native)
            if classe_explicite == "spare" and remplacement and genre in _FEUILLES:
                classe_vdev = "spare"
            elif classe_explicite in (None, "data", classe):
                # OpenZFS peut écrire normal pour les enfants d'un groupe log.
                classe_vdev = classe if classe_native is None or classe_explicite else None
            else:
                rejets += 1
                continue
            reserve = classe == "spare"
            if etat in {"AVAIL", "INUSE"} and not reserve:
                rejets += 1
                continue
            identifiant = f"{pool}:{guid}"
            occurrences[identifiant].append(_Vdev(
                nom, genre, classe_vdev, etat, parent, noeud.get("path"), "used_by" in noeud,
                remplacement, reserve,
            ))
            if "vdevs" in noeud:
                if genre in _FEUILLES or reserve or classe == "cache" or not noeud["vdevs"]:
                    rejets += 1
                else:
                    parcourir(noeud["vdevs"], pool, classe, identifiant, profondeur + 1,
                              remplacement or genre in {"spare", "replacing"})
            elif genre in _GROUPES:
                rejets += 1

    for nom, pool in pools.items():
        champs = pool if type(pool) is dict else {}
        guid = _guid(champs.get("guid"))
        nom_interne = champs.get("name")
        nom_valide = _nom_pool_valide(nom)
        if not nom_valide or guid is None or nom_interne != nom:
            rejets += 1
            # Les noms et le GUID sont des indices indépendants sur une entrée rejetée.
            noms = {candidat for candidat in (nom, nom_interne) if _nom_pool_valide(candidat)}
            if noms:
                identites_rejetees.update((candidat, guid) for candidat in noms)
            elif guid is not None:
                identites_rejetees.add((None, guid))
            continue
        guids_pools[guid] += 1
        identites_pools.add((nom, guid))
        racines = pool.get("vdevs")
        # La racine représente le pool. Selon le rapport, ses métadonnées peuvent
        # omettre le GUID et le type. Seuls ses enfants sont des vdevs inventoriés.
        if (type(racines) is dict and racines.keys() == {nom}
                and type(racine := racines[nom]) is dict and racine.get("name") == nom
                and racine.get("vdev_type", "root") == "root" and racine.get("vdevs")):
            parcourir(racine["vdevs"], guid, "data")
        else:
            rejets += 1
        for cle, classe in _CLASSES.items():
            if cle in pool:
                parcourir(pool[cle], guid, classe)
    identites_en_collision = {(nom, guid) for nom, guid in identites_pools if guids_pools[guid] > 1}
    identites_rejetees.update(identites_en_collision)
    identites_pools.difference_update(identites_en_collision)
    return (*_resoudre_identites(occurrences, guids_pools, rejets), identites_pools, identites_rejetees)


def _resoudre_identites(occurrences, guids_pools, rejets):
    resultat = {}
    contradictoires = any(nombre > 1 for nombre in guids_pools.values())
    for identifiant, observations in occurrences.items():
        if guids_pools[identifiant.partition(":")[0]] > 1:
            rejets += len(observations)
            continue
        vdev, *autres = dict.fromkeys(observations)
        if not autres:
            resultat[identifiant] = vdev
            continue
        # Un spare actif figure à la fois dans l'arbre et dans la liste des spares.
        if len(autres) == 1 and vdev.reserve != autres[0].reserve:
            reserve, actif = (vdev, autres[0]) if vdev.reserve else (autres[0], vdev)
            if (reserve.etat == "INUSE" and not reserve.utilise_par_autre_pool
                    and actif.sous_remplacement and actif.parent != identifiant
                    and reserve.nom == actif.nom and reserve.genre == actif.genre
                    and actif.genre in {"disk", "dspare"}
                    and (not reserve.chemin or not actif.chemin or reserve.chemin == actif.chemin)):
                # La liste spares établit le rôle. L’arbre actif établit l’état du vdev.
                resultat[identifiant] = replace(actif, classe="spare")
                continue
        contradictoires = True
        rejets += len(observations)
    return resultat, rejets, contradictoires


def _ressource_vdev(identifiant, vdev, index):
    identite = _identite_locale(_TYPE, identifiant)
    liens = []
    if vdev.parent is not None:
        if vdev.parent in index:
            liens.append({"type": _PARENT, "etat": "confirmee", "cible": _identite_locale(_TYPE, vdev.parent),
                          "provenance": {**_ORIGINE, "preuve": _PREUVE}})
        else:
            liens.append({"type": _PARENT, "etat": "non_resolue",
                          "cible": {"reference_native": vdev.parent, "type_ressource": _TYPE}, "provenance": _ORIGINE})
    if vdev.genre == "disk" and vdev.chemin and vdev.chemin.startswith("/dev/"):
        # Ce jeton désigne l'attache côté ZFS, sans révéler le chemin ni identifier un bloc Linux.
        liens.append({"type": _BLOC, "etat": "non_resolue",
                      "cible": {"reference_native": identifiant}, "provenance": _ORIGINE})
    sante, disponibilite = _ETATS.get(vdev.etat, (None, None))
    genre = f"{vdev.classe}.{vdev.genre}" if vdev.classe and vdev.genre in _GROUPES | _FEUILLES else None
    return {
        "identite": identite,
        "capacites": {},
        "attributs": {"genre_bloc": _information(genre, _ORIGINE)},
        "relations": _information(liens, _ORIGINE),
        "sante": _information(sante, _ORIGINE),
        "disponibilite": _information(disponibilite, _ORIGINE),
        "etat_natif": _information(vdev.etat if vdev.etat in _ETATS else None, _ORIGINE),
        "etat_administratif": _NON_DEMANDE,
        "occupation": dict.fromkeys(("utilisation_reelle", "provisionnement_logique"), _NON_DEMANDE),
    }


def _inventaire_topologie_zfs(*, budget: BudgetStockage | None = None):
    sections, diagnostics, _ = _projeter_rapport(*_collecter_topologie_zfs(budget=budget))
    return sections, diagnostics


def _projeter_rapport(stdout, code):
    diagnostics = [{"section": _SECTION, "code": code}] if code else []
    pools, erreur = _lire_pools(stdout) if stdout is not None else (None, None)
    if pools is None:
        if erreur:
            diagnostics.append({"section": _SECTION, "code": erreur})
        return {_SECTION: {"etat": "indisponible", "ressources": None,
                           "couverture": "inconnue", "nombre_rejets": 0}}, diagnostics, (set(), set(), {})
    index, rejets, contradictoires, identites_pools, identites_rejetees = _indexer_vdevs(pools)
    if rejets:
        diagnostics.append({"section": _SECTION, "code": "lignes_rejetees", "nombre": rejets})
    if contradictoires:
        diagnostics.append({"section": _SECTION, "code": "identites_vdevs_contradictoires"})
    ressources = []
    for identifiant, vdev in index.items():
        ressource = _ressource_vdev(identifiant, vdev, index)
        ressources.append(ressource)
        if ressource["attributs"]["genre_bloc"]["etat"] == "inconnu":
            diagnostics.append({"section": _SECTION, "code": "classification_vdev_inconnue",
                                "ressource": ressource["identite"]})
        if vdev.etat not in _ETATS or vdev.etat == "UNKNOWN":
            diagnostics.append({"section": _SECTION, "code": "etat_vdev_inconnu", "ressource": ressource["identite"]})
    # Les vdevs dont le GUID de pool est ambigu ont été retirés par l’indexeur.
    noms_par_guid = {guid: nom for nom, guid in identites_pools}
    rattachements = {}
    for identifiant in index:
        guid = identifiant.partition(":")[0]
        rattachements[identifiant] = (noms_par_guid[guid], guid)
    couverture = "limitee" if rejets or code == "permissions_insuffisantes" else "inconnue" if code else "complete"
    if couverture == "limitee":
        diagnostics.append({"section": _SECTION, "code": "couverture_limitee"})
    etat = "connu"
    if not ressources and not rejets and code:
        etat, ressources = "inconnu", None
    return {_SECTION: {"etat": etat, "ressources": ressources, "couverture": couverture,
                       "nombre_rejets": rejets}}, diagnostics, (identites_pools, identites_rejetees, rattachements)
