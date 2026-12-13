"""Inventaire PV, VG et LV issu des rapports LVM en lecture seule."""

import json
import re
import time
from collections import defaultdict
from graphlib import CycleError, TopologicalSorter

from labpilot.commun.json_strict import refuser_constante
from labpilot.stockage.stockage_budget import BudgetStockage, _instant, _somme_inferieure
from labpilot.stockage.stockage_contrats import CAPACITE_MAX, FormatIdentifiant, ProfilRessource, RegleChamp, RegleDiagnostic, RegleRelation, RegleSection, RegleTaux
from .stockage_linux_commun import _ANCRAGE, _INACTIF, _INACTIFS, _identite_locale, _information, _rapport_avec_budget
from labpilot.stockage.stockage_processus import _DELAI, _REPERTOIRES_SYSTEME, _VERROU_LVM, _executer_processus, _famille_disponible, _objet_json


_LVM_OPTIONS = ("--readonly", "--reportformat", "json", "--units", "b", "--nosuffix")
_COMMANDES_LVM = {
    "pv": ("pvs", (*_LVM_OPTIONS, "--options", "pv_uuid,pv_name,pv_size,pv_free,vg_uuid,vg_name,pv_major,pv_minor")),
    "vg": ("vgs", (*_LVM_OPTIONS, "--options", "vg_uuid,vg_name,vg_size,vg_free")),
    "lv": ("lvs", (*_LVM_OPTIONS, "--all", "--options",
                   "lv_uuid,lv_name,vg_uuid,lv_size,lv_attr,segtype,pool_lv,data_percent,metadata_percent,"
                   "vg_name,pool_lv_uuid,origin,origin_uuid,lv_role,data_lv,data_lv_uuid,metadata_lv,metadata_lv_uuid")),
}
_UUID_LVM = r"[A-Za-z0-9]{6}(?:-[A-Za-z0-9]{4}){5}-[A-Za-z0-9]{6}"
_NOM_LVM = r"[A-Za-z0-9._+\-]{1,128}"
_TYPES_LV = frozenset({"lvm_lv", "lvm_thin_pool", "lvm_thin_volume", "lvm_lv_interne", "lvm_snapshot", "lvm_snapshot_thin"})
_THINS = {"lvm_thin_volume", "lvm_snapshot_thin"}
_PORTEES_LVM = {"pv": "allocation_pv_lvm", "vg": "allocation_vg_lvm", "lv": "volume_logique_lvm"}
_PORTEES_DATA_LVM = {"lvm_thin_pool": "thin_pool_data", "lvm_thin_volume": "thin_volume_data",
                   "lvm_snapshot_thin": "thin_volume_data", "lvm_snapshot": "snapshot_data"}
_METRIQUES_LVM = {"occupation_data_rapportee": "data_percent", "occupation_metadonnees_rapportee": "metadata_percent"}
_CAPACITES_ALLOCATION = ("capacite_totale_octets", "capacite_utilisee_octets", "capacite_disponible_octets")
_CAPACITES_LV = ("capacite_totale_octets", "capacite_utilisee_octets", "capacite_provisionnee_octets")
_RELATIONS_COMPOSANTS_POOL = {"donnees_du_pool", "metadonnees_du_pool"}


def _profil_ressource_lvm(genre):
    methode = frozenset({_COMMANDES_LVM[genre][0]})
    portee = _PORTEES_LVM[genre]
    attendu = RegleChamp(True, frozenset({"connu", "inconnu"}), methode, {portee})
    facultatif = RegleChamp(False, frozenset({"connu", "inconnu", "non_demande"}), methode, {portee})
    relation = RegleRelation({"confirmee": methode, "non_resolue": methode},
                             {_COMMANDES_LVM[genre][0]: {"uuid_recoupe", "nom_unique_dans_vg", "bloc_recoupe"}}, True)
    taux = {}
    faits = set()
    metriques = {}
    attributs = {"nom": facultatif if genre == "pv" else attendu, "genre_bloc": attendu}
    if genre == "lv":
        champs = dict.fromkeys(_CAPACITES_LV, facultatif)
        champs["capacite_totale_octets"] = attendu
        attributs["lecture_seule"] = facultatif
        for nom, portees in (
            ("occupation_data_rapportee", set(_PORTEES_DATA_LVM.values())),
            ("occupation_metadonnees_rapportee", {"thin_pool_metadata"}),
        ):
            faits.add(nom)
            metriques[nom] = RegleChamp(
                False, frozenset({"connu", "inconnu", "non_applicable", "non_demande"}), methode, portees,
                # Une classification inconnue laisse l'applicabilité indéterminée.
                lambda identite, contexte, champ=nom: not contexte[champ] if champ in contexte else None,
            )
        relations = ("appartient_a_vg", "adosse_a_thin_pool", "snapshot_de", "donnees_du_pool", "metadonnees_du_pool")
    else:
        champs = dict.fromkeys(_CAPACITES_ALLOCATION, attendu)
        relations = ("appartient_a_vg", "porte_sur_bloc") if genre == "pv" else ()
        signature = (_COMMANDES_LVM[genre][0], portee, "logique")
        taux["utilisation_reelle"] = (RegleTaux(signature[0], "capacite_totale_octets", signature, signature),)
    return ProfilRessource(
        FormatIdentifiant(_UUID_LVM, 38, 38),
        {**_INACTIFS, **champs, "relations": attendu, "utilisation_reelle": facultatif,
         "provisionnement_logique": facultatif if genre == "lv" else _INACTIF},
        relations=dict.fromkeys(relations, relation), taux=taux, faits_booleens=faits,
        attributs=attributs, metriques=metriques,
    )


def _lire_rapport_lvm(genre, *, budget: BudgetStockage | None = None):
    commande, arguments = _COMMANDES_LVM[genre]
    executables = tuple(f"{repertoire}/{commande}" for repertoire in _REPERTOIRES_SYSTEME)
    if budget is None:
        stdout, stderr, retour, code = _executer_processus("lvm", executables, arguments, time.monotonic() + _DELAI)
    else:
        echeance = _somme_inferieure(_instant(budget.horloge()), _DELAI)
        stdout, stderr, retour, code = _executer_processus("lvm", executables, arguments, echeance, budget=budget)
    if code:
        return None, code
    permission = bool(re.search(rb"(?:Permission denied|Operation not permitted)\s*(?:$|\n)", stderr))
    if retour != 0:
        if permission:
            return None, "permissions_insuffisantes"
        if re.search(rb"(?im)^\s*(?:unrecogni[sz]ed|unknown|invalid) (?:field|option|column)\b", stderr):
            return None, "format_non_supporte"
        return None, "echec_commande"
    try:
        document = json.loads(stdout, object_pairs_hook=_objet_json, parse_constant=refuser_constante, parse_float=str)
    except (ValueError, RecursionError):
        return None, "structure_invalide"
    rapports = document.get("report") if type(document) is dict else None
    if not rapports or type(rapports) is not list:
        return None, "structure_invalide"
    lignes = []
    for rapport in rapports:
        if type(rapport) is not dict or type(rapport.get(genre)) is not list:
            return None, "structure_invalide"
        lignes.extend(rapport[genre])
    diagnostic = "permissions_insuffisantes" if permission else "avertissement_lvm" if stderr.strip() else None
    return lignes, diagnostic


def _rapports_lvm(*, budget: BudgetStockage | None = None):
    if not _VERROU_LVM.acquire(blocking=False):
        return dict.fromkeys(_COMMANDES_LVM, (None, "collecte_lvm_en_cours"))
    try:
        rapports = {}
        for genre in _COMMANDES_LVM:
            if budget is not None:
                # Sous le même verrou, le lanceur vérifie le résiduel puis la racine à chaque commande.
                rapports[genre] = _rapport_avec_budget(budget, _lire_rapport_lvm, genre)
            elif _famille_disponible("lvm"):
                rapports[genre] = _lire_rapport_lvm(genre)
            else:
                rapports[genre] = None, "processus_lvm_residuel"
        return rapports
    finally:
        _VERROU_LVM.release()


def _uuid_lvm(valeur):
    return valeur if type(valeur) is str and re.fullmatch(_UUID_LVM, valeur) else None


def _nom_lvm(valeur):
    if type(valeur) is str and valeur.startswith("[") and valeur.endswith("]"):
        valeur = valeur[1:-1]
    return valeur if type(valeur) is str and re.fullmatch(_NOM_LVM, valeur) and valeur not in {".", ".."} else None


def _octets_lvm(valeur):
    if type(valeur) is str and len(valeur) <= 64 and re.fullmatch(r"[0-9]{1,39}(?:\.0+)?", valeur.strip()):
        valeur = int(valeur.strip().partition(".")[0])
    return valeur if type(valeur) is int and 0 <= valeur <= CAPACITE_MAX else None


def _pourcentage_lvm(valeur):
    if type(valeur) is int and 0 <= valeur <= 100:
        return str(valeur)
    if type(valeur) is not str or len(valeur) > 64:
        return None
    valeur = valeur.strip()
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", valeur):
        return None
    entier, _, fraction = valeur.partition(".")
    if int(entier) > 100 or (int(entier) == 100 and fraction.strip("0")):
        return None
    return valeur


def _attributs_lv(ligne):
    attr = ligne.get("lv_attr")
    return attr if type(attr) is str and re.fullmatch(r"[A-Za-z0-9-]{10}", attr) else ""


def _classification_lv(ligne):
    attr = _attributs_lv(ligne)
    segment = ligne.get("segtype")
    role = ligne.get("lv_role")
    prive = type(role) is str and "private" in {element.strip() for element in role.split(",")}
    nom = ligne.get("lv_name")
    interne = prive or (type(nom) is str and nom.startswith("[") and nom.endswith("]") and _nom_lvm(nom))
    code = attr[:1]
    if interne or code in {"T", "e", "i", "I", "l"}:
        type_, genre = "lvm_lv_interne", "lv_interne"
    elif segment == "thin-pool" and code in {"", "t"}:
        type_, genre = "lvm_thin_pool", "thin_pool"
    elif segment == "thin" and code in {"", "V"}:
        uuid, nom_origine, invalide = _reference_lvm(ligne, "origin_uuid", "origin")
        if not invalide and (uuid or nom_origine):
            type_, genre = "lvm_snapshot_thin", "snapshot_thin"
        else:
            # LVM émet deux chaînes vides quand aucune origine n'est renseignée.
            sans_origine = ligne.get("origin_uuid") == ligne.get("origin") == ""
            type_, genre = "lvm_thin_volume", "thin_volume" if sans_origine else None
    elif (segment == "snapshot" and code in {"", "s", "S"}) or (
        code in {"s", "S"} and segment in (None, "linear", "striped")
    ):
        type_, genre = "lvm_snapshot", "snapshot"
    elif type(segment) is str and (segment in {"linear", "striped", "mirror"}
                                   or re.fullmatch(r"raid[0-9]+[a-z0-9_]*", segment)) and code in {
                                       "", "-", "m", "M", "r", "R", "o", "O",
                                   }:
        type_, genre = "lvm_lv", "lv"
    else:
        type_, genre = "lvm_lv", None
    lecture_seule = {"r": True, "R": True, "w": False}.get(attr[1:2])
    return type_, genre, lecture_seule


def _reference_lvm(ligne, champ_uuid, champ_nom):
    uuid, nom = ligne.get(champ_uuid), ligne.get(champ_nom)
    identifiant, libelle = _uuid_lvm(uuid), _nom_lvm(nom)
    invalide = ((uuid not in (None, "") and identifiant is None) or (nom not in (None, "") and libelle is None))
    return identifiant, libelle, invalide


def _bloc_lvm(ligne):
    valeurs = [_octets_lvm(ligne.get(champ)) for champ in ("pv_major", "pv_minor")]
    appareil = ":".join(map(str, valeurs)) if all(valeur is not None and valeur < 2**32 for valeur in valeurs) else None
    if appareil == "0:0":
        appareil = None
    source = ligne.get("pv_name")
    nom = None
    if type(source) is str and source.startswith("/dev/"):
        nom = _nom_lvm(source.removeprefix("/dev/").removeprefix("mapper/"))
    return appareil, nom


def _normaliser_ligne_lvm(genre, ligne):
    if type(ligne) is not dict or (identifiant := _uuid_lvm(ligne.get(f"{genre}_uuid"))) is None:
        return None
    taille = _octets_lvm(ligne.get(f"{genre}_size"))
    libre = _octets_lvm(ligne.get(f"{genre}_free")) if genre != "lv" else None
    mesures_invalides = ligne.get(f"{genre}_size") not in (None, "") and taille is None
    if genre != "lv":
        mesures_invalides |= ligne.get(f"{genre}_free") not in (None, "") and libre is None
    vg = _reference_lvm(ligne, "vg_uuid", "vg_name")
    if genre == "pv":
        appareil, nom = _bloc_lvm(ligne)
    else:
        appareil, nom = None, _nom_lvm(ligne.get(f"{genre}_name"))
    type_, classification, lecture_seule = _classification_lv(ligne) if genre == "lv" else (f"lvm_{genre}", genre, None)
    references = {}
    pourcentages = {}
    if genre == "lv":
        for relation, champ in (("adosse_a_thin_pool", "pool_lv"), ("snapshot_de", "origin"),
                                ("donnees_du_pool", "data_lv"), ("metadonnees_du_pool", "metadata_lv")):
            references[relation] = _reference_lvm(ligne, f"{champ}_uuid", champ)
        for nom_metrique, champ in _METRIQUES_LVM.items():
            valeur = _pourcentage_lvm(ligne.get(champ))
            mesures_invalides |= ligne.get(champ) not in (None, "") and valeur is None
            pourcentages[nom_metrique] = valeur
    return identifiant, {
        "identite": _identite_locale(type_, identifiant), "classe": classification, "nom": nom,
        "taille": taille, "libre": libre, "mesures_invalides": mesures_invalides,
        "vg": vg, "pv_orphelin": genre == "pv" and ligne.get("vg_uuid") == "" and not any(vg),
        "appareil": appareil, "lecture_seule": lecture_seule,
        "permission_lv": _attributs_lv(ligne)[1:2] if genre == "lv" else "",
        "references": references, "pourcentages": pourcentages,
    }


def _indexer_lvm(genre, lignes):
    ressources, nombre, rejets, conflits = {}, defaultdict(int), 0, set()
    for ligne in lignes:
        normalisee = _normaliser_ligne_lvm(genre, ligne)
        if normalisee is None:
            rejets += 1
            continue
        identifiant, ressource = normalisee
        nombre[identifiant] += 1
        if identifiant in ressources and ressources[identifiant] != ressource:
            conflits.add(identifiant)
        ressources[identifiant] = ressource
    for identifiant in conflits:
        del ressources[identifiant]
        rejets += nombre[identifiant]
    return ressources, rejets, bool(conflits)


def _lien_lvm(origine, type_, cible, preuve=None):
    if preuve is None:
        return {"type": type_, "cible": {"reference_native": cible}, "etat": "non_resolue", "provenance": origine}
    return {"type": type_, "cible": cible, "etat": "confirmee", "provenance": {**origine, "preuve": preuve}}


def _cible_lvm(ressource, reference, volumes, par_nom):
    """Distingue un recoupement impossible d'une contradiction observée."""
    identifiant, nom, invalide = reference
    uuid_vg, nom_vg, vg_invalide = ressource["vg"]
    if invalide or vg_invalide:
        return None, True
    noms = par_nom.get((uuid_vg, nom), ())
    cible = volumes.get(identifiant) if identifiant is not None else noms[0] if len(noms) == 1 else None
    if cible is None:
        return None, identifiant is not None and bool(noms)
    cible_vg, cible_nom_vg, cible_vg_invalide = cible["vg"]
    if (cible is ressource or cible_vg_invalide
            or (uuid_vg is not None and cible_vg is not None and cible_vg != uuid_vg)
            or (nom_vg is not None and cible_nom_vg not in (None, nom_vg))
            or (nom is not None and cible["nom"] not in (None, nom))):
        return None, True
    if uuid_vg is None or cible_vg is None or (nom is not None and cible["nom"] is None):
        return None, False
    return cible, False


def _origine_snapshot_compatible(type_, ressource, cible, volumes, par_nom):
    cible_type = cible["identite"]["type_ressource"]
    # Un COW peut prendre pour origine un LV de données classique ou thin.
    # Un autre COW, un pool ou un composant interne ne convient pas.
    if not (cible_type in _THINS or cible["classe"] == "lv"):
        return False
    if type_ == "lvm_snapshot":
        return True
    if type_ != "lvm_snapshot_thin":
        return False
    # Une origine externe peut être un LV classique ou un thin LV d'un autre pool.
    # Seul « r » établit la permission native en lecture seule, contrairement à « R ».
    if cible["permission_lv"] == "r":
        return True
    if cible_type in _THINS:
        pool, _ = _cible_lvm(ressource, ressource["references"]["adosse_a_thin_pool"], volumes, par_nom)
        pool_origine, _ = _cible_lvm(cible, cible["references"]["adosse_a_thin_pool"], volumes, par_nom)
        return pool is not None and pool is pool_origine and pool["identite"]["type_ressource"] == "lvm_thin_pool"
    return False


def _relations_lvm(genre, ressource, groupes, volumes, par_nom, blocs, origine):
    liens = []
    incomplete = False
    uuid_vg, nom_vg, vg_invalide = ressource["vg"]
    if genre != "vg" and not ressource["pv_orphelin"]:
        cible = groupes.get(uuid_vg)
        if cible is not None and not vg_invalide and (nom_vg is None or cible["nom"] == nom_vg):
            liens.append(_lien_lvm(origine, "appartient_a_vg", cible["identite"], "uuid_recoupe"))
        elif uuid_vg or nom_vg:
            liens.append(_lien_lvm(origine, "appartient_a_vg", uuid_vg or nom_vg))
        else:
            incomplete = True
    if genre == "pv":
        appareil, nom = ressource["appareil"], ressource["nom"]
        bloc = blocs.get(appareil)
        info_taille = bloc["capacites"]["capacite_totale_octets"] if bloc else None
        if (bloc and nom is not None and bloc["attributs"]["nom"]["valeur"] == nom
                and info_taille["etat"] == "connu" and ressource["taille"] is not None
                and ressource["taille"] <= info_taille["valeur"]):
            liens.append(_lien_lvm(origine, "porte_sur_bloc", bloc["identite"], "bloc_recoupe"))
        elif appareil or nom:
            liens.append(_lien_lvm(origine, "porte_sur_bloc", appareil or nom))
        else:
            incomplete = True
    if genre == "lv":
        type_ = ressource["identite"]["type_ressource"]
        for relation, reference in ressource["references"].items():
            identifiant, nom, invalide = reference
            attendue = ((relation == "adosse_a_thin_pool" and type_ in _THINS)
                        or (relation in _RELATIONS_COMPOSANTS_POOL and type_ == "lvm_thin_pool")
                        or (relation == "snapshot_de" and (type_ in {"lvm_snapshot", "lvm_snapshot_thin"}
                            or (type_ in _THINS and ressource["classe"] is None))))
            if identifiant is None and nom is None:
                incomplete |= attendue or invalide
                continue
            cible, _ = _cible_lvm(ressource, reference, volumes, par_nom)
            if cible is not None:
                cible_type = cible["identite"]["type_ressource"]
                if relation == "snapshot_de":
                    compatible = _origine_snapshot_compatible(type_, ressource, cible, volumes, par_nom)
                elif relation == "adosse_a_thin_pool":
                    compatible = type_ in _THINS and cible_type == "lvm_thin_pool"
                else:
                    compatible = type_ == "lvm_thin_pool" and cible_type == "lvm_lv_interne"
                if compatible:
                    preuve = "uuid_recoupe" if identifiant is not None else "nom_unique_dans_vg"
                    liens.append(_lien_lvm(origine, relation, cible["identite"], preuve))
                    continue
            incomplete |= attendue
            liens.append(_lien_lvm(origine, relation, identifiant or nom))
    return liens, incomplete


def _mesure_lvm(origine, identite, portee):
    return {**origine, "perimetre_mesure": {"ressource": identite, "portee": portee, "nature": "logique"},
            "observation": origine["methode"] + "-1"}


def _ressource_lvm(genre, ressource, liens, relations_incompletes):
    identite = ressource["identite"]
    type_ = identite["type_ressource"]
    origine = {**_ANCRAGE, "methode": _COMMANDES_LVM[genre][0]}
    provenance = _mesure_lvm(origine, identite, _PORTEES_LVM[genre])
    non_demande = {"etat": "non_demande", "valeur": None}
    inconnu = _information(None, origine)
    erreurs = []
    if ressource["mesures_invalides"]:
        erreurs.append("mesures_lvm_invalides")
    if relations_incompletes:
        erreurs.append("relations_lvm_incompletes")
    if ressource["classe"] is None:
        erreurs.append("classification_lvm_inconnue")
    taille, libre = ressource["taille"], ressource["libre"]
    capacites = {"capacite_totale_octets": _information(taille, provenance), "capacite_utilisee_octets": inconnu}
    attributs = {"nom": _information(ressource["nom"], origine), "genre_bloc": _information(ressource["classe"], origine)}
    taux = inconnu
    occupation = {"provisionnement_logique": non_demande}
    faits, metriques = {}, {}
    if genre == "lv":
        occupation["provisionnement_logique"] = inconnu
        attributs["lecture_seule"] = _information(ressource["lecture_seule"], origine)
        provisionnee = taille if type_ in _THINS or ressource["classe"] == "lv" else None
        capacites["capacite_provisionnee_octets"] = _information(provisionnee, provenance)
        for nom, portee in (("occupation_data_rapportee", _PORTEES_DATA_LVM.get(type_)),
                            ("occupation_metadonnees_rapportee", "thin_pool_metadata" if type_ == "lvm_thin_pool" else None)):
            if portee:
                faits[nom] = True
                metriques[nom] = _information(ressource["pourcentages"][nom], _mesure_lvm(origine, identite, portee))
            elif ressource["classe"] is not None or type_ in _THINS:
                faits[nom] = False
                metriques[nom] = {"etat": "non_applicable", "valeur": None}
            else:
                metriques[nom] = inconnu
    else:
        capacites["capacite_disponible_octets"] = _information(libre, provenance)
        if taille is not None and libre is not None:
            if libre <= taille:
                capacites["capacite_utilisee_octets"] = _information(taille - libre, provenance)
                mesure = provenance["perimetre_mesure"]
                taux = {"etat": "connu", "valeur": None, "provenance": {**origine, "perimetre_mesure": mesure,
                    "operandes": {"numerateur": {"champ": "capacite_utilisee_octets", "perimetre_mesure": mesure},
                                  "denominateur": {"champ": "capacite_totale_octets", "perimetre_mesure": mesure}}}}
            else:
                erreurs.append("capacites_lvm_incoherentes")
    occupation["utilisation_reelle"] = taux
    return {
        "identite": identite, "capacites": capacites, "attributs": attributs, "occupation": occupation,
        "relations": _information(None if relations_incompletes and not liens else liens, origine),
        **dict.fromkeys(_INACTIFS, non_demande),
        **({"faits": faits, "metriques": metriques} if metriques else {}),
    }, erreurs


def _verifier_liens_lv(relations, origine):
    parents = {
        identifiant: {lien["cible"]["identifiant_natif"] for lien in liens
                      if lien["etat"] == "confirmee" and lien["type"] != "appartient_a_vg"}
        for identifiant, (liens, _) in relations.items()
    }
    tri = TopologicalSorter(parents)
    try:
        tri.prepare()
    except CycleError:
        ordonnables = set()
        while tri.is_active():
            prets = tri.get_ready()
            ordonnables.update(prets)
            tri.done(*prets)
    else:
        ordonnables = parents.keys()
    for identifiant, (liens, incomplete) in relations.items():
        composants = [lien["cible"] for lien in liens if lien["etat"] == "confirmee"
                      and lien["type"] in _RELATIONS_COMPOSANTS_POOL]
        composant_contradictoire = len(composants) == 2 and composants[0] == composants[1]
        for index, lien in enumerate(liens):
            if lien["etat"] == "confirmee" and lien["type"] != "appartient_a_vg":
                cible = lien["cible"]["identifiant_natif"]
                if cible not in ordonnables or (composant_contradictoire and lien["cible"] == composants[0]):
                    liens[index] = _lien_lvm(origine, lien["type"], cible)
                    incomplete |= lien["type"] in _RELATIONS_COMPOSANTS_POOL
        relations[identifiant] = liens, incomplete


def _inventaire_lvm(blocs, *, budget: BudgetStockage | None = None):
    """Les causes internes du lanceur avec budget restent à traduire avant projection publique."""
    rapports = _rapports_lvm() if budget is None else _rapports_lvm(budget=budget)
    index = {genre: _indexer_lvm(genre, lignes or []) for genre, (lignes, _) in rapports.items()}
    volumes = index["lv"][0]
    groupes = index["vg"][0]
    par_nom = defaultdict(list)
    # Un rapport tronqué ou partiellement rejeté ne prouve pas l'unicité d'un nom.
    if rapports["lv"][1] is None and index["lv"][1] == 0:
        for volume in volumes.values():
            if volume["vg"][0] is not None and volume["nom"] is not None:
                par_nom[volume["vg"][0], volume["nom"]].append(volume)
    for volume in volumes.values():
        if volume["identite"]["type_ressource"] == "lvm_snapshot_thin":
            origine, contradictoire = _cible_lvm(volume, volume["references"]["snapshot_de"], volumes, par_nom)
            if contradictoire or (origine is not None and origine["identite"]["type_ressource"] in {
                "lvm_thin_pool", "lvm_lv_interne", "lvm_snapshot",
            }):
                volume["identite"]["type_ressource"] = "lvm_thin_volume"
                volume["classe"] = None
    origine_lv = {**_ANCRAGE, "methode": "lvs"}
    relations_lv = {identifiant: _relations_lvm("lv", entree, groupes, volumes, par_nom, blocs, origine_lv)
                    for identifiant, entree in volumes.items()}
    _verifier_liens_lv(relations_lv, origine_lv)
    sections, diagnostics = {}, []
    for genre, (lignes, code) in rapports.items():
        nom = f"lvm_{genre}"
        ressources, rejets, conflits = index[genre]
        if code:
            diagnostics.append({"section": nom, "code": code})
        if lignes is None:
            sections[nom] = {"etat": "indisponible", "ressources": None, "nombre_rejets": 0, "couverture": "inconnue"}
            continue
        etat = "connu"
        couverture = "limitee" if rejets or code == "permissions_insuffisantes" else "inconnue" if code else "complete"
        if couverture == "limitee":
            diagnostics.append({"section": nom, "code": "couverture_limitee"})
        if rejets:
            diagnostics.append({"section": nom, "code": "lignes_rejetees", "nombre": rejets})
        if conflits:
            diagnostics.append({"section": nom, "code": "identites_lvm_contradictoires"})
        sortie = []
        for identifiant, entree in ressources.items():
            origine = {**_ANCRAGE, "methode": _COMMANDES_LVM[genre][0]}
            if genre == "lv":
                liens, incompletes = relations_lv[identifiant]
            else:
                liens, incompletes = _relations_lvm(genre, entree, groupes, volumes, par_nom, blocs, origine)
            ressource, erreurs = _ressource_lvm(genre, entree, liens, incompletes)
            sortie.append(ressource)
            diagnostics.extend({"section": nom, "code": erreur, "ressource": ressource["identite"]} for erreur in erreurs)
        if couverture == "inconnue" and not sortie:
            etat, sortie = "inconnu", None
        sections[nom] = {"etat": etat, "ressources": sortie, "nombre_rejets": rejets, "couverture": couverture}
    return sections, diagnostics


_SECTIONS = {
    "lvm_pv": RegleSection({"lvm_pv"}, {"pvs"}),
    "lvm_vg": RegleSection({"lvm_vg"}, {"vgs"}),
    "lvm_lv": RegleSection(_TYPES_LV, {"lvs"}),
}
_RESSOURCES = {
    "lvm_pv": _profil_ressource_lvm("pv"), "lvm_vg": _profil_ressource_lvm("vg"),
    **dict.fromkeys(_TYPES_LV, _profil_ressource_lvm("lv")),
}
_METHODES = frozenset({"pvs", "vgs", "lvs"})
_PORTEES = frozenset(_PORTEES_LVM.values()) | set(_PORTEES_DATA_LVM.values()) | {"thin_pool_metadata"}
_DIAGNOSTICS = {
    **{code: RegleDiagnostic("erreur", True) for code in ("collecte_lvm_en_cours", "processus_lvm_residuel")},
    **{code: RegleDiagnostic("limitation", True) for code in ("avertissement_lvm", "identites_lvm_contradictoires")},
    **{code: RegleDiagnostic("limitation", True, {"ressource"}) for code in (
        "classification_lvm_inconnue", "capacites_lvm_incoherentes", "mesures_lvm_invalides", "relations_lvm_incompletes",
    )},
}
_DEMANDE = {
    "lvm_pv": frozenset({"attributs.nom", "utilisation_reelle"}),
    "lvm_vg": frozenset({"utilisation_reelle"}),
    "lvm_lv": frozenset({"attributs.lecture_seule", "utilisation_reelle", "provisionnement_logique",
                         "capacite_utilisee_octets", "capacite_provisionnee_octets",
                         *(f"metriques.{nom}" for nom in _METRIQUES_LVM)}),
}
