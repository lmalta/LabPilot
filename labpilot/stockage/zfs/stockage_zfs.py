"""Inventaire des pools ZFS importés visibles par le processus LabPilot."""

import re
from collections import Counter, defaultdict

from labpilot.stockage import stockage_processus
from labpilot.stockage.stockage_budget import BudgetStockage
from labpilot.stockage.stockage_contrats import (
    CAPACITE_MAX,
    FormatIdentifiant,
    ProfilRessource,
    RegleChamp,
    RegleDiagnostic,
    RegleRelation,
    RegleSection,
    RegleTaux,
)
from labpilot.stockage.linux.stockage_linux_commun import _ANCRAGE, _INACTIF, _identite_locale, _information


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
# Les restrictions supplémentaires de création ne s'appliquent pas aux pools existants.
_NOMS_RESERVES = frozenset({"mirror", "raidz", "draid"})


_LIEN_POOL = "pool_zfs"


_NOM_POOL = FormatIdentifiant(
    r"[A-Za-z][A-Za-z0-9_.: -]{0,238}", 1, 239, lambda nom: nom not in _NOMS_RESERVES,
)


def _nom_pool_valide(nom):
    return _NOM_POOL.accepte(nom)


def _entier_decimal(texte, chiffres, maximum):
    if not 1 <= len(texte) <= chiffres or not texte.isascii() or not texte.isdecimal():
        return None
    entier = int(texte)
    return entier if entier <= maximum else None


def _guid_canonique_valide(guid):
    entier = _entier_decimal(guid, 20, 2**64 - 1)
    return entier is not None and guid == str(entier)


_GUID = FormatIdentifiant(r"0|[1-9][0-9]{0,19}", 1, 20, _guid_canonique_valide)


def _relation_pool(methodes, format_reference):
    return RegleRelation(
        {"declaree": methodes, "non_resolue": methodes},
        exige_resolution=True,
        references_natives={(_ANCRAGE["source"], "zfs_pool"): format_reference},
    )


_SECTIONS = {_SECTION: RegleSection({"zfs_pool"}, _METHODES)}
_RESSOURCES = {"zfs_pool": ProfilRessource(
    _GUID,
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

def _collecter_pools_zfs(*, budget: BudgetStockage | None = None):
    return stockage_processus._collecter_zfs(_collecter_sous_verrou, budget=budget)


def _collecter_sous_verrou(*, budget: BudgetStockage | None = None):
    stdout, stderr, retour, code = stockage_processus._executer_zfs_sous_verrou(
        _EXECUTABLES, _ARGUMENTS, budget=budget,
    )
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


def _decoder_champ_natif(champ):
    try:
        return champ.decode("utf-8")
    except UnicodeDecodeError:
        return ""


def _indexer_pools(stdout):
    lignes_par_guid = {}
    guids_par_nom = defaultdict(set)
    occurrences = Counter()
    contradictoires = set()
    identites_rejetees = set()
    rejets = 0
    for ligne in stdout.removesuffix(b"\n").split(b"\n") if stdout else ():
        champs = ligne.split(b"\t", 2)
        nom = _decoder_champ_natif(champs[0])
        nom = nom if _nom_pool_valide(nom) else None
        texte_guid = _decoder_champ_natif(champs[1]) if len(champs) >= 2 else ""
        entier_guid = _entier_decimal(texte_guid, 20, 2**64 - 1)
        guid = str(entier_guid) if entier_guid is not None else None
        mesures = _decoder_champ_natif(champs[2]).split("\t") if len(champs) == 3 else []
        if len(mesures) != 4 or nom is None or guid is None:
            rejets += 1
            if nom is not None or guid is not None:
                identites_rejetees.add((nom, guid))
            continue
        occurrences[guid] += 1
        guids_par_nom[nom].add(guid)
        # La comparaison passe par le GUID canonique et les colonnes d'origine.
        donnees = [nom, *mesures]
        if guid in lignes_par_guid and lignes_par_guid[guid] != donnees:
            contradictoires.add(guid)
        lignes_par_guid[guid] = donnees
    for guids in guids_par_nom.values():
        if len(guids) > 1:
            contradictoires.update(guids)
    for guid in contradictoires:
        del lignes_par_guid[guid]
        rejets += occurrences[guid]
    identites_rejetees.update(
        (nom, guid) for nom, guids in guids_par_nom.items() for guid in guids if guid in contradictoires
    )
    identites_pools = {(colonnes[0], guid) for guid, colonnes in lignes_par_guid.items()}
    return lignes_par_guid, rejets, bool(contradictoires), (identites_pools, identites_rejetees)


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


def _inventaire_pools_zfs(*, budget: BudgetStockage | None = None):
    sections, diagnostics, _ = _projeter_rapport(*_collecter_pools_zfs(budget=budget))
    return sections, diagnostics


def _projeter_rapport(stdout, code):
    diagnostics = [{"section": _SECTION, "code": code}] if code else []
    if stdout is None:
        return {_SECTION: {"etat": "indisponible", "ressources": None,
                           "couverture": "inconnue", "nombre_rejets": 0}}, diagnostics, (set(), set())
    lignes, rejets, contradictoires, index = _indexer_pools(stdout)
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
                       "nombre_rejets": rejets}}, diagnostics, index
