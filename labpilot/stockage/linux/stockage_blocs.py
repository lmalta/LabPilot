"""Périphériques blocs visibles et relations de leur topologie Linux."""

import re
from collections import defaultdict
from graphlib import CycleError, TopologicalSorter

from labpilot.stockage.stockage_budget import BudgetStockage
from labpilot.stockage.stockage_contrats import CAPACITE_MAX, FormatIdentifiant, ProfilRessource
from labpilot.stockage.stockage_contrats import RegleChamp, RegleDiagnostic, RegleRelation, RegleSection
from .stockage_linux_commun import BlocObserve, _ANCRAGE, _INACTIF, _information, _rapport_avec_budget
from labpilot.stockage.stockage_processus import _REPERTOIRES_SYSTEME, _VERROU_LSBLK, _executer_inventaire, _famille_disponible


_ARGUMENTS = ("--json", "--bytes", "--tree", "--output", "NAME,KNAME,TYPE,MAJ:MIN,PKNAME,SIZE,MODEL,RM,RO")
_EXECUTABLES = tuple(f"{repertoire}/lsblk" for repertoire in _REPERTOIRES_SYSTEME)
_IDENTIFIANT = r"(?:0|[1-9][0-9]{0,9}):(?:0|[1-9][0-9]{0,9})"
_NOM = r"[A-Za-z0-9][A-Za-z0-9_.+!\-]{0,127}"
_TYPES = {
    "disk": "bloc", "rom": "bloc", "part": "partition", "loop": "loop", "mpath": "multipath",
    "dm": "device_mapper", "crypt": "device_mapper", "lvm": "device_mapper",
    "linear": "device_mapper", "striped": "device_mapper", "dmraid": "device_mapper",
    **dict.fromkeys(("md", "raid0", "raid1", "raid4", "raid5", "raid6", "raid10"), "raid_logiciel"),
}
_ORIGINE = {**_ANCRAGE, "methode": "lsblk"}
_METHODE = frozenset({"lsblk"})
_DEMANDE = {"blocs": frozenset({"attributs.modele", "attributs.amovible", "attributs.lecture_seule"})}
_FACULTATIF = RegleChamp(False, frozenset({"connu", "inconnu", "non_demande"}), _METHODE)
_ATTENDU = RegleChamp(True, frozenset({"connu", "inconnu"}), _METHODE)
_RELATION = RegleRelation(
    {"confirmee": _METHODE, "non_resolue": _METHODE},
    {"lsblk": frozenset({"arbre_lsblk", "pkname_recoupe"})},
    exige_resolution=True,
)
_BLOC = ProfilRessource(
    FormatIdentifiant(_IDENTIFIANT, 3, 21),
    {
        **dict.fromkeys(("sante", "disponibilite", "etat_administratif", "etat_natif",
                         "utilisation_reelle", "provisionnement_logique"), _INACTIF),
        "relations": _ATTENDU,
        "capacite_totale_octets": RegleChamp(True, _ATTENDU.etats, _METHODE, frozenset({"bloc_adressable"})),
    },
    relations={"partition_de": _RELATION, "adosse_a": _RELATION},
    attributs={
        "nom": _ATTENDU, "genre_bloc": _ATTENDU, "modele": _FACULTATIF,
        "amovible": _FACULTATIF, "lecture_seule": _FACULTATIF,
    },
)
_SECTIONS = {"blocs": RegleSection(frozenset(_TYPES.values()), _METHODE)}
_RESSOURCES = dict.fromkeys(_TYPES.values(), _BLOC)
_METHODES = _METHODE
_PORTEES = frozenset({"bloc_adressable"})
_DIAGNOSTICS = {
    **{code: RegleDiagnostic("erreur", True) for code in ("collecte_lsblk_en_cours", "processus_lsblk_residuel")},
    **{code: RegleDiagnostic("limitation", True) for code in (
        "avertissement_lsblk", "identites_bloc_contradictoires", "topologie_bloc_incoherente",
    )},
    **{code: RegleDiagnostic("limitation", True, frozenset({"champ"})) for code in (
        "classification_bloc_inconnue", "relations_bloc_incompletes",
    )},
}


def _collecter_lsblk(*, budget: BudgetStockage | None = None):
    if not _VERROU_LSBLK.acquire(blocking=False):
        return None, "collecte_lsblk_en_cours"
    try:
        if not _famille_disponible("lsblk"):
            return None, "processus_lsblk_residuel"
        lignes, code = _executer_inventaire(
            "lsblk", _EXECUTABLES, _ARGUMENTS, b"lsblk:", "blockdevices", "avertissement_lsblk",
            budget=budget,
        )
        return lignes, "processus_lsblk_residuel" if code == "processus_residuel" else code
    finally:
        _VERROU_LSBLK.release()


def _nom(valeur):
    return valeur if type(valeur) is str and re.fullmatch(_NOM, valeur) and valeur not in {".", ".."} else None


def _modele(valeur):
    if type(valeur) is not str or len(valeur) > 128 or not valeur.isprintable():
        return None
    valeur = valeur.strip()
    return valeur if valeur and not valeur.startswith("/") and ":/" not in valeur and "\\" not in valeur else None


def _booleen(valeur):
    if type(valeur) is bool:
        return valeur
    if (type(valeur) is int and valeur in (0, 1)) or (type(valeur) is str and valeur in ("0", "1")):
        return valeur in (1, "1")
    return None


def _identifiant_bloc(identifiant):
    if (type(identifiant) is not str or not re.fullmatch(_IDENTIFIANT, identifiant)
            or any(int(partie) >= 2**32 for partie in identifiant.split(":"))):
        return None
    return identifiant


def _lire_bloc(ligne):
    identifiant = _identifiant_bloc(ligne.get("maj:min"))
    if identifiant is None:
        return None
    taille = ligne.get("size")
    if type(taille) is str and re.fullmatch(r"0|[1-9][0-9]{0,38}", taille):
        taille = int(taille)
    if taille is not None and (type(taille) is not int or not 0 <= taille <= CAPACITE_MAX):
        return None
    genre = ligne.get("type")
    genre = genre if type(genre) is str and genre in _TYPES else None
    return identifiant, {
        "kname": _nom(ligne.get("kname")), "nom": _nom(ligne.get("name")), "genre_bloc": genre,
        "taille": taille, "modele": _modele(ligne.get("model")), "amovible": _booleen(ligne.get("rm")),
        "lecture_seule": _booleen(ligne.get("ro")),
    }


def _indexer(lignes):
    occurrences = defaultdict(list)
    pile = [(ligne, None, None, False) for ligne in reversed(lignes)]
    rejets = 0
    topologie_invalide = False
    while pile:
        ligne, parent, nom_parent, imbrique = pile.pop()
        if type(ligne) is not dict:
            rejets += 1
            continue
        bloc = _lire_bloc(ligne)
        enfants = ligne.get("children")
        enfants_invalides = enfants is not None and type(enfants) is not list
        identifiant = None
        if bloc is None:
            rejets += 1
        else:
            identifiant, attributs = bloc
            pkname = _nom(ligne.get("pkname"))
            reference_inexploitable = pkname is None and ligne.get("pkname") is not None
            relation_incertaine = reference_inexploitable or (imbrique and parent is None and nom_parent is None)
            occurrences[identifiant].append((attributs, parent, nom_parent, pkname, relation_incertaine))
        if type(enfants) is list:
            reference = _nom(ligne.get("kname")) or _identifiant_bloc(ligne.get("maj:min"))
            pile.extend((enfant, identifiant, reference, True) for enfant in reversed(enfants))
        elif enfants_invalides:
            topologie_invalide = True
    return occurrences, rejets, topologie_invalide


def _fusionner(occurrences):
    blocs = {}
    par_nom = defaultdict(set)
    contradictoires = set()
    for identifiant, lignes in occurrences.items():
        attributs = {}
        for nom in lignes[0][0]:
            valeurs = {champs[nom] for champs, *_ in lignes if champs[nom] is not None}
            if nom == "kname":
                for kname in valeurs:
                    par_nom[kname].add(identifiant)
            if len(valeurs) > 1:
                contradictoires.add(identifiant)
            attributs[nom] = next(iter(valeurs)) if len(valeurs) == 1 else None
        blocs[identifiant] = attributs
    for ids in par_nom.values():
        if len(ids) > 1:
            contradictoires.update(ids)
    for identifiant in contradictoires:
        del blocs[identifiant]
    noms = {bloc["kname"]: identifiant for identifiant, bloc in blocs.items() if bloc["kname"] is not None}
    return blocs, noms, contradictoires


def _topologie(occurrences, blocs, noms):
    parents = {}
    non_resolus = {}
    incertains = set()
    incoherente = False
    for identifiant, bloc in blocs.items():
        lignes = occurrences[identifiant]
        parents_arbre = {parent for _, parent, _, _, _ in lignes if parent in blocs}
        references = set()
        incomplets = {parent or nom for _, parent, nom, _, _ in lignes if parent not in blocs and (parent or nom)}
        if bloc["genre_bloc"] is None or any(incertain for *_, incertain in lignes):
            incertains.add(identifiant)
        for _, parent, _, pkname, _ in lignes:
            if pkname is None:
                continue
            cible = noms.get(pkname)
            if cible is None:
                incomplets.add(pkname)
            elif cible not in parents_arbre:
                if parent is None or bloc["genre_bloc"] == "part":
                    references.add(cible)
                else:
                    incomplets.add(pkname)
                    incoherente = True
        chemin = {**dict.fromkeys(references, "pkname_recoupe"), **dict.fromkeys(parents_arbre, "arbre_lsblk")}
        if bloc["genre_bloc"] == "part" and (
            len(chemin) > 1 or (chemin and (incomplets or identifiant in incertains))
            or any(blocs[cible]["genre_bloc"] == "part" for cible in chemin)
        ):
            incomplets.update(chemin)
            chemin.clear()
            incoherente = True
        parents[identifiant] = chemin
        non_resolus[identifiant] = incomplets
        if bloc["genre_bloc"] == "part" and not (chemin or incomplets):
            incertains.add(identifiant)

    tri = TopologicalSorter(parents)
    try:
        tri.prepare()
    except CycleError:
        incoherente = True
        ordonnables = set()
        while tri.is_active():
            prets = tri.get_ready()
            ordonnables.update(prets)
            tri.done(*prets)
        for identifiant in parents.keys() - ordonnables:
            chemin = parents[identifiant]
            for cible in chemin.keys() - ordonnables:
                non_resolus[identifiant].add(cible)
                del chemin[cible]
    return parents, non_resolus, incertains, incoherente


def _identite(identifiant, bloc):
    return {**_ANCRAGE, "type_ressource": _TYPES.get(bloc["genre_bloc"], "bloc"), "identifiant_natif": identifiant}


def _ressource(identifiant, blocs, parents, non_resolus, relations_incertaines):
    bloc = blocs[identifiant]
    identite = _identite(identifiant, bloc)
    type_lien = "partition_de" if bloc["genre_bloc"] == "part" else "adosse_a"
    liens = [
        {"type": type_lien, "etat": "confirmee", "cible": _identite(cible, blocs[cible]),
         "provenance": {**_ORIGINE, "preuve": preuve}}
        for cible, preuve in parents.items()
    ]
    liens.extend(
        {"type": type_lien, "etat": "non_resolue", "cible": {"reference_native": reference}, "provenance": _ORIGINE}
        for reference in non_resolus
    )
    non_demande = {"etat": "non_demande", "valeur": None}
    return {
        "identite": identite,
        "capacites": {"capacite_totale_octets": _information(bloc["taille"], {
            **_ORIGINE, "perimetre_mesure": {"ressource": identite, "portee": "bloc_adressable", "nature": "logique"},
        })},
        "attributs": {nom: _information(bloc[nom], _ORIGINE) for nom in ("nom", "genre_bloc", "modele", "amovible", "lecture_seule")},
        "relations": _information(None if relations_incertaines and not liens else liens, _ORIGINE),
        **dict.fromkeys(("sante", "disponibilite", "etat_administratif", "etat_natif"), non_demande),
        "occupation": dict.fromkeys(("utilisation_reelle", "provisionnement_logique"), non_demande),
    }


def _inventaire_blocs(*, budget: BudgetStockage | None = None):
    sections, diagnostics, _ = _observer_blocs(budget=budget)
    return sections, diagnostics


def _observations_internes(occurrences, blocs, parents, non_resolus, incertains, inventaire_incertain):
    dependants = defaultdict(set)
    for enfant, adossements in parents.items():
        genre = blocs[enfant]["genre_bloc"]
        for parent in adossements:
            dependants[parent].add(genre)
    return tuple(
        BlocObserve(
            identifiant, bloc["kname"], bloc["genre_bloc"],
            inventaire_incertain or identifiant in incertains or bool(non_resolus[identifiant])
            or None in dependants[identifiant]
            or any(champs["kname"] is None or champs["genre_bloc"] is None for champs, *_ in occurrences[identifiant]),
            bool(parents[identifiant]), frozenset(dependants[identifiant] - {None}),
        )
        for identifiant, bloc in sorted(blocs.items())
    )


def _observer_blocs(*, inclure_observations=False, budget: BudgetStockage | None = None):
    """Avec la racine Linux, conserver les codes de budget pour traduction avant projection publique."""
    lignes, diagnostic = _collecter_lsblk() if budget is None else _rapport_avec_budget(budget, _collecter_lsblk)
    observations = ()
    codes = {diagnostic} if diagnostic else set()
    diagnostics_ressources = []
    ressources, nombre = None, 0
    etat, couverture = "indisponible", "inconnue"
    if lignes is not None:
        occurrences, nombre, arbre_invalide = _indexer(lignes)
        blocs, noms, contradictoires = _fusionner(occurrences)
        if contradictoires:
            codes.add("identites_bloc_contradictoires")
            nombre += sum(len(occurrences[identifiant]) for identifiant in contradictoires)
        parents, non_resolus, incertains, incoherente = _topologie(occurrences, blocs, noms)
        if arbre_invalide or incoherente:
            codes.add("topologie_bloc_incoherente")
        if diagnostic or arbre_invalide:
            incertains.update(blocs)
        if inclure_observations:
            observations = _observations_internes(
                occurrences, blocs, parents, non_resolus, incertains,
                bool(diagnostic or nombre or arbre_invalide or incoherente),
            )
        ressources = []
        for identifiant, bloc in blocs.items():
            incertain = identifiant in incertains
            ressource = _ressource(identifiant, blocs, parents[identifiant], non_resolus[identifiant], incertain)
            ressources.append(ressource)
            cible = {"section": "blocs", "ressource": ressource["identite"]}
            if bloc["genre_bloc"] is None:
                diagnostics_ressources.append({**cible, "champ": "attributs.genre_bloc", "code": "classification_bloc_inconnue"})
            if incertain:
                diagnostics_ressources.append({**cible, "champ": "relations", "code": "relations_bloc_incompletes"})
        etat, couverture = "connu", "complete"
        if nombre or arbre_invalide or diagnostic == "permissions_insuffisantes":
            couverture = "limitee"
        elif diagnostic == "avertissement_lsblk":
            couverture = "inconnue"
            if not ressources:
                etat, ressources = "inconnu", None
        if couverture == "limitee":
            codes.add("couverture_limitee")
    diagnostics = [{"section": "blocs", "code": code} for code in sorted(codes)] + diagnostics_ressources
    if nombre:
        diagnostics.append({"section": "blocs", "code": "lignes_rejetees", "nombre": nombre})
    return {"blocs": {
        "etat": etat, "ressources": ressources, "nombre_rejets": nombre, "couverture": couverture,
    }}, diagnostics, observations
