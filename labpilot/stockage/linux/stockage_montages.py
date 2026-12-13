"""Montages, systèmes de fichiers et mesures locales supervisées."""

import json
import re
import sys
import time
from collections import defaultdict
from graphlib import CycleError, TopologicalSorter

from labpilot.commun.json_strict import refuser_constante
from .stockage_blocs import _IDENTIFIANT, _identifiant_bloc, _nom
from labpilot.stockage.stockage_budget import AcquisitionInterdite, BudgetStockage, _fin, _instant, _somme_inferieure
from labpilot.stockage.stockage_contrats import CAPACITE_MAX, FormatIdentifiant, ProfilRessource, RegleChamp, RegleDiagnostic, RegleRelation, RegleSection, RegleTaux
from .stockage_linux_commun import _ANCRAGE, _INACTIF, _INACTIFS, _identite_locale, _information, _rapport_avec_budget
from labpilot.stockage.stockage_processus import (
    _DELAI_NETTOYAGE, _REPERTOIRES_SYSTEME, _VERROU_FINDMNT, _VERROU_MESURES, _executer_inventaire,
    _executer_processus, _famille_disponible, _objet_json,
)


_ARGUMENTS_FINDMNT = ("--kernel", "--json", "--list", "--output", "ID,PARENT,MAJ:MIN,SOURCE,TARGET,FSTYPE,FSROOT")
_EXECUTABLES_FINDMNT = tuple(f"{repertoire}/findmnt" for repertoire in _REPERTOIRES_SYSTEME)
_FINDMNT = frozenset({"findmnt"})
_FSTATVFS = frozenset({"fstatvfs"})
_FS_SUR_BLOC = frozenset({"ext2", "ext3", "ext4", "xfs"})
_FS_LOCAUX = _FS_SUR_BLOC | {"btrfs", "f2fs", "zfs", "vfat", "exfat", "ntfs", "ntfs3", "iso9660", "udf"}
_FS_DISTANTS = {"nfs", "nfs4", "cifs", "smb", "smb3", "smbfs", "9p", "ceph"}
_FS_VIRTUELS = {"autofs", "tmpfs", "devtmpfs", "proc", "sysfs", "overlay", "ramfs", "devpts", "cgroup",
                "cgroup2", "securityfs", "tracefs", "debugfs", "mqueue", "nsfs", "bpf", "hugetlbfs"}
_TYPES_FS = frozenset({"systeme_fichiers", "systeme_fichiers_local", "systeme_fichiers_distant", "systeme_fichiers_virtuel"})
_DELAI_MESURE = 0.5
_BUDGET_MESURES = 3.0
_MAX_MESURES = 12
_CAPACITES_FS = ("capacite_totale_octets", "capacite_utilisee_octets", "capacite_disponible_octets")
_METRIQUES_FS = ("espace_libre_non_disponible_octets", "inodes_totaux", "inodes_utilises", "inodes_disponibles")
_ETATS_MESURE = frozenset({"connu", "inconnu", "indisponible", "non_applicable"})


def _mesure_non_applicable(identite, faits):
    mesurable = faits.get("mesurable")
    return None if mesurable is None else not mesurable

_MESURE_FS = RegleChamp(True, _ETATS_MESURE, _FSTATVFS, frozenset({"superbloc"}), _mesure_non_applicable)
_RELATIONS_MONTAGE = RegleRelation(
    {"confirmee": _FINDMNT, "non_resolue": _FINDMNT},
    {"findmnt": frozenset({"identifiant_montage", "meme_observation", "source_bloc_recoupee"})},
    exige_resolution=True,
)
_INFO_MONTAGE = RegleChamp(True, frozenset({"connu", "inconnu"}), _FINDMNT)
_ATTRIBUT_MONTAGE = RegleChamp(False, frozenset({"connu", "inconnu", "non_demande"}), _FINDMNT)
_MONTAGE = ProfilRessource(
    FormatIdentifiant(r"[1-9][0-9]{0,19}", 1, 20),
    {**_INACTIFS, "relations": _INFO_MONTAGE, "utilisation_reelle": _INACTIF, "provisionnement_logique": _INACTIF},
    relations={"parent_montage": _RELATIONS_MONTAGE, "monte": _RELATIONS_MONTAGE},
    faits_booleens=frozenset({"montage_local"}),
    attributs={"type_fs": _INFO_MONTAGE, "point_montage_local": _ATTRIBUT_MONTAGE},
)
_SYSTEME_FICHIERS = ProfilRessource(
    FormatIdentifiant(r"(?:montage-[1-9][0-9]{0,19}|bloc-" + _IDENTIFIANT + r")", 6, 32),
    {**_INACTIFS, **dict.fromkeys(_CAPACITES_FS, _MESURE_FS), "relations": _ATTRIBUT_MONTAGE,
     "utilisation_reelle": _MESURE_FS, "provisionnement_logique": _INACTIF},
    relations={"porte_sur": _RELATIONS_MONTAGE},
    taux={"utilisation_reelle": (RegleTaux(
        "fstatvfs", "capacite_totale_octets", ("fstatvfs", "superbloc", "logique"), ("fstatvfs", "superbloc", "logique"),
    ),)},
    faits_booleens=frozenset({"mesurable"}),
    metriques=dict.fromkeys(_METRIQUES_FS, _MESURE_FS),
    attributs={"type_fs": _INFO_MONTAGE},
)


def _collecter_findmnt(*, budget: BudgetStockage | None = None):
    if not _VERROU_FINDMNT.acquire(blocking=False):
        return None, "collecte_findmnt_en_cours"
    try:
        if not _famille_disponible("findmnt"):
            return None, "processus_findmnt_residuel"
        lignes, code = _executer_inventaire(
            "findmnt", _EXECUTABLES_FINDMNT, _ARGUMENTS_FINDMNT, b"findmnt:", "filesystems", "avertissement_findmnt",
            budget=budget,
        )
        return lignes, "processus_findmnt_residuel" if code == "processus_residuel" else code
    finally:
        _VERROU_FINDMNT.release()

# L'enfant reçoit une entrée findmnt normalisée et exécute ce programme fixe en mode isolé.
_SONDE_FSTATVFS = r'''
import json
import os
import re
import stat
import sys

identifiant, parent, appareil, racine, cible, type_fs = sys.argv[1:]
composants = cible.strip("/").split("/") if cible != "/" else []
types_traversables = {
    b"ext2", b"ext3", b"ext4", b"xfs", b"btrfs", b"f2fs", b"zfs", b"vfat", b"exfat",
    b"ntfs", b"ntfs3", b"iso9660", b"udf", b"tmpfs", b"devtmpfs", b"overlay", b"ramfs",
}

def decoder(champ):
    return re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m[1], 8)]), champ)

def plan_resolution():
    attendue = (identifiant.encode(), parent.encode(), appareil.encode(), os.fsencode(racine),
                os.fsencode(cible), type_fs.encode())
    prefixes = [os.fsencode("/" + "/".join(composants[:i])) for i in range(len(composants) + 1)]
    par_cible = {}
    chemins = set(prefixes)
    with open("/proc/self/mountinfo", "rb") as table:
        for ligne in table:
            gauche, separateur, droite = ligne.partition(b" - ")
            valeurs = gauche.split()
            if not separateur or len(valeurs) < 6:
                return None
            chemin = decoder(valeurs[4])
            if chemin not in chemins:
                continue
            genre = droite.split(b" ", 1)[0]
            if chemin in par_cible or genre not in types_traversables:
                return None
            par_cible[chemin] = (*valeurs[:3], decoder(valeurs[3]), chemin, genre)
    if b"/" not in par_cible or par_cible.get(attendue[4]) != attendue:
        return None
    plan = [par_cible[b"/"]]
    for chemin in prefixes[1:]:
        precedente = plan[-1]
        entree = par_cible.get(chemin, precedente)
        if entree != precedente and entree[1] != precedente[0]:
            return None
        plan.append(entree)
    return plan

def verifier_fd(fd, entree):
    with open(f"/proc/self/fdinfo/{fd}", "rb") as flux:
        ids = [ligne.split(b":", 1)[1].strip() for ligne in flux if ligne.startswith(b"mnt_id:")]
    statut = os.fstat(fd)
    dev = statut.st_dev
    return (not stat.S_ISLNK(statut.st_mode) and ids == [entree[0]]
            and f"{os.major(dev)}:{os.minor(dev)}".encode() == entree[2])

try:
    if not cible.startswith("/") or any(nom in {"", ".", ".."} for nom in composants):
        sys.exit(3)
    plan = plan_resolution()
    if plan is None:
        sys.exit(3)
    options = os.O_PATH | os.O_CLOEXEC | os.O_NOFOLLOW
    fd = os.open("/", options | os.O_DIRECTORY)
    try:
        if not verifier_fd(fd, plan[0]):
            sys.exit(3)
        for index, nom in enumerate(composants, 1):
            flags = options | os.O_DIRECTORY if index < len(composants) else options
            suivant = os.open(nom, flags, dir_fd=fd)
            precedent, fd = fd, suivant
            os.close(precedent)
            if not verifier_fd(fd, plan[index]):
                sys.exit(3)
        if plan_resolution() != plan:
            sys.exit(3)
        stats = os.fstatvfs(fd)
        if not verifier_fd(fd, plan[-1]) or plan_resolution() != plan:
            sys.exit(3)
    finally:
        os.close(fd)
    print(json.dumps({nom: getattr(stats, nom) for nom in (
        "f_blocks", "f_frsize", "f_bfree", "f_bavail", "f_files", "f_ffree", "f_favail",
    )}))
except PermissionError:
    sys.exit(4)
except (OSError, ValueError):
    sys.exit(5)
'''


def _mesurer_montage(montage, echeance, *, budget: BudgetStockage | None = None):
    arguments = ("-I", "-S", "-c", _SONDE_FSTATVFS, *(
        montage[champ] for champ in ("id", "parent", "appareil", "racine", "cible", "type_fs")
    ))
    stdout, stderr, retour, code = _executer_processus(
        "fstatvfs", (sys.executable,), arguments, echeance, 4096, budget=budget,
    )
    if code in {"budget_global_temps_epuise", "budget_global_volume_epuise", "reserve_nettoyage_insuffisante"}:
        return None, code
    if code == "processus_residuel":
        return None, "mesure_processus_residuel"
    if code == "delai_depasse":
        return None, "mesure_delai_depasse"
    if code == "permissions_insuffisantes" or retour == 4:
        return None, "mesure_permissions_insuffisantes"
    if retour == 3:
        return None, "mesure_montage_divergent"
    if code or retour != 0 or stderr:
        return None, "mesure_echec"
    try:
        compteurs = json.loads(stdout, object_pairs_hook=_objet_json, parse_constant=refuser_constante)
    except (ValueError, RecursionError):
        return None, "mesure_echec"
    if type(compteurs) is not dict:
        return None, "mesure_echec"
    return compteurs, None


def _id_montage(valeur):
    if type(valeur) is int and 0 < valeur < 2**64:
        return str(valeur)
    if type(valeur) is str and re.fullmatch(r"[1-9][0-9]{0,19}", valeur) and int(valeur) < 2**64:
        return valeur
    return None


def _chemin_montage(valeur):
    if (type(valeur) is str and valeur.startswith("/") and valeur.isprintable()
            and len(valeur.encode("utf-8")) <= 4096 and "//" not in valeur
            and not {".", ".."}.intersection(valeur.split("/"))):
        return valeur
    return None


def _lire_montages(lignes):
    montages = {}
    contradictoires = set()
    occurrences = defaultdict(int)
    rejets = 0
    for ligne in lignes:
        if type(ligne) is not dict or (identifiant := _id_montage(ligne.get("id"))) is None:
            rejets += 1
            continue
        occurrences[identifiant] += 1
        type_fs = ligne.get("fstype")
        if type(type_fs) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,63}", type_fs):
            type_fs = None
        racine = _chemin_montage(ligne.get("fsroot"))
        source = ligne.get("source")
        nom_source = None
        if type(source) is str and source.startswith("/dev/"):
            chemin, crochet, sous_racine = source.removeprefix("/dev/").partition("[")
            if not crochet or (racine is not None and sous_racine == racine + "]"):
                nom_source = _nom(chemin.removeprefix("mapper/"))
        montage = {
            "id": identifiant, "parent": _id_montage(ligne.get("parent")),
            "appareil": _identifiant_bloc(ligne.get("maj:min")), "type_fs": type_fs,
            "racine": racine, "cible": _chemin_montage(ligne.get("target")), "nom_source": nom_source,
        }
        if identifiant in montages and montage != montages[identifiant]:
            contradictoires.add(identifiant)
        montages[identifiant] = montage
    rejets += sum(occurrences[identifiant] for identifiant in contradictoires)
    for identifiant in contradictoires:
        del montages[identifiant]
    return montages, rejets, bool(contradictoires)


def _type_systeme_fichiers(type_fs):
    if type_fs in _FS_LOCAUX:
        return "systeme_fichiers_local"
    if type_fs in _FS_DISTANTS:
        return "systeme_fichiers_distant"
    if type_fs in _FS_VIRTUELS or (type_fs is not None and type_fs.startswith("fuse")):
        return "systeme_fichiers_virtuel"
    return "systeme_fichiers"


def _lien_montage(type_, cible, preuve=None):
    origine = {**_ANCRAGE, "methode": "findmnt"}
    if preuve is None:
        return {"type": type_, "cible": {"reference_native": cible}, "etat": "non_resolue", "provenance": origine}
    return {"type": type_, "cible": cible, "etat": "confirmee", "provenance": {**origine, "preuve": preuve}}


def _parents_montages(montages):
    parents = {
        identifiant: (montage["parent"],) if montage["parent"] in montages
        and (montage["parent"] != identifiant or montage["cible"] != "/") else ()
        for identifiant, montage in montages.items()
    }
    tri = TopologicalSorter(parents)
    try:
        tri.prepare()
    except CycleError:
        confirmables = set()
        while tri.is_active():
            prets = tri.get_ready()
            confirmables.update(prets)
            tri.done(*prets)
        return confirmables
    return montages.keys()


def _regrouper_systemes(montages, blocs):
    types_appareils = defaultdict(set)
    par_cible = defaultdict(list)
    for montage in montages.values():
        types_appareils[montage["appareil"]].add(montage["type_fs"])
        if montage["cible"] is not None:
            par_cible[montage["cible"]].append(montage)
    groupes = {}
    for montage in montages.values():
        appareil = montage["appareil"]
        bloc = blocs.get(appareil)
        type_fs = montage["type_fs"]
        # Seuls les FS à un seul périphérique dont la source concorde sont regroupés.
        recoupe = (
            type_fs in _FS_SUR_BLOC and bloc is not None and not appareil.startswith("0:")
            and len(types_appareils[appareil]) == 1 and montage["nom_source"] is not None
            and montage["nom_source"] == bloc["attributs"]["nom"]["valeur"]
        )
        cle = f"bloc-{appareil}" if recoupe else f"montage-{montage['id']}"
        type_ = _type_systeme_fichiers(type_fs)
        groupe = groupes.setdefault(cle, {"identite": _identite_locale(type_, cle), "montages": [], "candidats": [],
                                         "type_fs": type_fs, "bloc": bloc["identite"] if recoupe else None})
        groupe["montages"].append(montage)
        cible = montage["cible"]
        if not (recoupe and cible and montage["racine"] is not None and montage["parent"]):
            continue
        if len(par_cible[cible]) != 1:
            continue
        # Écarte notamment les chemins traversant un automount inventorié.
        morceaux = cible.strip("/").split("/") if cible != "/" else []
        ancetres = ["/" + "/".join(morceaux[:i]) for i in range(len(morceaux))]
        if any(
            autre["type_fs"] == "autofs" or _type_systeme_fichiers(autre["type_fs"]) in {
                "systeme_fichiers_distant", "systeme_fichiers",
            } or (autre["type_fs"] or "").startswith("fuse")
            for ancetre in ancetres for autre in par_cible.get(ancetre, [])
        ):
            continue
        groupe["candidats"].append(montage)
    return groupes


def _compteurs_valides(compteurs, champs):
    valeurs = tuple(compteurs.get(champ) for champ in champs)
    if all(type(valeur) is int and 0 <= valeur <= CAPACITE_MAX for valeur in valeurs):
        return valeurs
    return None


def _normaliser_mesure(compteurs):
    capacites = _compteurs_valides(compteurs, ("f_blocks", "f_frsize", "f_bfree", "f_bavail"))
    inodes = _compteurs_valides(compteurs, ("f_files", "f_ffree", "f_favail"))
    valeurs = {}
    erreurs = []
    if capacites is not None:
        blocs, taille, libres, disponibles = capacites
        if taille > 0 and disponibles <= libres <= blocs and blocs * taille <= CAPACITE_MAX:
            valeurs.update(zip(_CAPACITES_FS, (blocs * taille, (blocs - libres) * taille, disponibles * taille)))
            valeurs["espace_libre_non_disponible_octets"] = (libres - disponibles) * taille
    if not valeurs:
        erreurs.append("compteurs_capacite_invalides")
    if inodes is not None:
        total, libres, disponibles = inodes
        if disponibles <= libres <= total:
            valeurs.update(zip(_METRIQUES_FS[1:], (total, total - libres, disponibles)))
    if "inodes_totaux" not in valeurs:
        erreurs.append("compteurs_inodes_invalides")
    return valeurs, erreurs


def _refus_mesure(budget, fin_locale, debut):
    """Comparer les limites originales. À égalité la racine prime."""
    budget.verifier_integrite()
    globale = budget.echeance <= fin_locale
    reste = _somme_inferieure(min(budget.echeance, fin_locale), -debut)
    temps = "budget_global_temps_epuise" if globale else "mesure_budget_epuise"
    if reste <= 0:
        return temps
    if not budget.octets_restants:
        return "budget_global_volume_epuise"
    if reste <= _DELAI_NETTOYAGE:
        return "reserve_nettoyage_insuffisante" if globale else "mesure_reserve_insuffisante"
    if reste < _DELAI_MESURE + _DELAI_NETTOYAGE:
        return temps
    return None


def _mesures_systemes(groupes, *, budget: BudgetStockage | None = None):
    candidats = [(cle, min(groupe["candidats"], key=lambda m: (m["racine"] != "/", int(m["id"]))))
                 for cle, groupe in sorted(groupes.items()) if groupe["candidats"]]
    mesures = {}
    if not candidats:
        return mesures
    if not _VERROU_MESURES.acquire(blocking=False):
        return dict.fromkeys((cle for cle, _ in candidats), (None, "mesures_en_cours"))
    try:
        horloge = time.monotonic if budget is None else budget.horloge
        fin_locale = horloge() + _BUDGET_MESURES if budget is None else _fin(_instant(horloge()), _BUDGET_MESURES)
        for index, (cle, montage) in enumerate(candidats):
            if budget is None:
                debut = horloge()
            else:
                budget.verifier_integrite()
            if not _famille_disponible("fstatvfs"):
                code = "mesure_processus_residuel"
            elif index >= _MAX_MESURES:
                code = "mesure_budget_epuise"
            elif budget is not None:
                debut = _instant(horloge())
                code = _refus_mesure(budget, fin_locale, debut)
                if code is None:
                    mesures[cle] = _rapport_avec_budget(budget, _mesurer_montage, montage, _fin(debut, _DELAI_MESURE))
                    continue
            elif fin_locale - debut < _DELAI_MESURE + _DELAI_NETTOYAGE:
                code = "mesure_budget_epuise"
            else:
                mesures[cle] = _mesurer_montage(montage, debut + _DELAI_MESURE)
                continue
            mesures[cle] = None, code
    except AcquisitionInterdite:
        if budget is None:
            raise
        budget.signaler_violation(volume_inconnu=False)
        for cle, _ in candidats:
            mesures.setdefault(cle, (None, "acquisition_interdite"))
    finally:
        _VERROU_MESURES.release()
    return mesures


def _ressource_fs(groupe, resultat_mesure):
    identite = groupe["identite"]
    liens = [_lien_montage("porte_sur", groupe["bloc"], "source_bloc_recoupee")] if groupe["bloc"] else []
    origine = {**_ANCRAGE, "methode": "findmnt"}
    faits = {}
    erreurs = []
    valeurs = {}
    etat = "inconnu"
    compteurs, erreur = resultat_mesure
    if groupe["candidats"]:
        faits["mesurable"] = True
        if erreur:
            etat = "indisponible"
            erreurs.append(erreur)
        else:
            valeurs, erreurs = _normaliser_mesure(compteurs)
    elif identite["type_ressource"] == "systeme_fichiers":
        erreurs.append("classification_fs_inconnue")
    elif groupe["type_fs"] in _FS_SUR_BLOC:
        erreurs.append("mesure_locale_non_etablie")
    else:
        faits["mesurable"] = False
        etat = "non_applicable"
    perimetre = {"ressource": identite, "portee": "superbloc", "nature": "logique"}
    provenance = {**_ANCRAGE, "methode": "fstatvfs", "perimetre_mesure": perimetre, "observation": "statvfs-1"}
    non_demande = {"etat": "non_demande", "valeur": None}
    absent = {"etat": etat, "valeur": None}
    infos = {nom: _information(valeurs[nom], provenance) if nom in valeurs else absent
             for nom in (*_CAPACITES_FS, *_METRIQUES_FS)}
    taux = absent
    if _CAPACITES_FS[0] in valeurs:
        taux = {"etat": "connu", "valeur": None, "provenance": {
            **_ANCRAGE, "methode": "fstatvfs", "perimetre_mesure": perimetre,
            "operandes": {
                "numerateur": {"champ": _CAPACITES_FS[1], "perimetre_mesure": perimetre},
                "denominateur": {"champ": _CAPACITES_FS[0], "perimetre_mesure": perimetre},
            },
        }}
    return {
        "identite": identite, "faits": faits,
        "capacites": {nom: infos[nom] for nom in _CAPACITES_FS}, "metriques": {nom: infos[nom] for nom in _METRIQUES_FS},
        "occupation": {"utilisation_reelle": taux, "provisionnement_logique": non_demande},
        "attributs": {"type_fs": _information(groupe["type_fs"], origine)},
        "relations": _information(liens if groupe["bloc"] else None, origine),
        **dict.fromkeys(_INACTIFS, non_demande),
    }, erreurs


def _inventaire_montages(blocs, *, budget: BudgetStockage | None = None):
    """Les causes internes de budget devront être traduites avant projection publique."""
    lignes, diagnostic = _collecter_findmnt() if budget is None else _rapport_avec_budget(budget, _collecter_findmnt)
    noms_sections = ("montages", "systemes_fichiers")
    diagnostics = [{"section": nom, "code": diagnostic} for nom in noms_sections] if diagnostic else []
    if lignes is None:
        return dict.fromkeys(noms_sections, {"etat": "indisponible", "ressources": None,
                                           "nombre_rejets": 0, "couverture": "inconnue"}), diagnostics
    montages, rejets, contradictoires = _lire_montages(lignes)
    groupes = _regrouper_systemes(montages, blocs)
    confirmables = _parents_montages(montages)
    for groupe in groupes.values():
        groupe["candidats"] = [montage for montage in groupe["candidats"] if montage["id"] in confirmables]
    if rejets or diagnostic:
        # Un inventaire incomplet peut masquer un montage intermédiaire.
        for groupe in groupes.values():
            groupe["candidats"].clear()
    mesures = _mesures_systemes(groupes, budget=budget)
    ressources_montages = []
    ressources_fs = []
    origine = {**_ANCRAGE, "methode": "findmnt"}
    for cle, groupe in groupes.items():
        fs, erreurs = _ressource_fs(groupe, mesures.get(cle, (None, None)))
        ressources_fs.append(fs)
        diagnostics.extend({"section": "systemes_fichiers", "code": code, "ressource": fs["identite"]} for code in erreurs)
        for montage in groupe["montages"]:
            identifiant = montage["id"]
            identite = _identite_locale("montage", identifiant)
            local = groupe["identite"]["type_ressource"] == "systeme_fichiers_local"
            parent = montage["parent"]
            liens = [_lien_montage("monte", fs["identite"], "meme_observation")]
            if identifiant in confirmables and parent in montages and parent != identifiant:
                liens.append(_lien_montage("parent_montage", _identite_locale("montage", parent), "identifiant_montage"))
            elif parent is not None and parent != identifiant:
                liens.append(_lien_montage("parent_montage", parent))
            elif parent != identifiant or montage["cible"] != "/":
                diagnostics.append({"section": "montages", "code": "topologie_montage_incomplete", "ressource": identite})
            non_demande = {"etat": "non_demande", "valeur": None}
            ressources_montages.append({
                "identite": identite, "faits": {"montage_local": local}, "capacites": {},
                "attributs": {"type_fs": _information(montage["type_fs"], origine),
                              "point_montage_local": _information(montage["cible"] if local else None, origine)},
                "relations": _information(liens, origine),
                "occupation": dict.fromkeys(("utilisation_reelle", "provisionnement_logique"), non_demande),
                **dict.fromkeys(_INACTIFS, non_demande),
            })
    couverture = ("limitee" if rejets or diagnostic == "permissions_insuffisantes" else
                  "inconnue" if diagnostic else "complete")
    sections = {}
    for nom, ressources in zip(noms_sections, (ressources_montages, ressources_fs)):
        section = {"etat": "connu", "ressources": ressources, "nombre_rejets": rejets, "couverture": couverture}
        if couverture == "inconnue" and not ressources:
            section.update(etat="inconnu", ressources=None)
        if couverture == "limitee":
            diagnostics.append({"section": nom, "code": "couverture_limitee"})
        if rejets:
            diagnostics.append({"section": nom, "code": "lignes_rejetees", "nombre": rejets})
        if contradictoires:
            diagnostics.append({"section": nom, "code": "montages_contradictoires"})
        sections[nom] = section
    return sections, diagnostics


_SECTIONS = {
    "montages": RegleSection({"montage"}, _FINDMNT),
    "systemes_fichiers": RegleSection(_TYPES_FS, _FINDMNT | _FSTATVFS),
}
_RESSOURCES = {"montage": _MONTAGE, **dict.fromkeys(_TYPES_FS, _SYSTEME_FICHIERS)}
_METHODES = _FINDMNT | _FSTATVFS
_PORTEES = frozenset({"superbloc"})
_DIAGNOSTICS = {
    **{code: RegleDiagnostic("erreur", True) for code in ("collecte_findmnt_en_cours", "processus_findmnt_residuel")},
    **{code: RegleDiagnostic("limitation", True) for code in ("avertissement_findmnt", "montages_contradictoires")},
    **{code: RegleDiagnostic("limitation", True, {"ressource"}) for code in (
        "classification_fs_inconnue", "topologie_montage_incomplete", "mesure_locale_non_etablie",
        "mesure_delai_depasse", "mesure_budget_epuise", "mesure_processus_residuel", "mesure_echec",
        "mesure_montage_divergent", "mesure_permissions_insuffisantes", "compteurs_capacite_invalides",
        "compteurs_inodes_invalides", "mesures_en_cours",
    )},
}
_DEMANDE = {
    "montages": frozenset({"attributs.point_montage_local"}),
    "systemes_fichiers": frozenset({"relations"}),
}
