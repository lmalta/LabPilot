"""Inventaire des filesystems et volumes visibles dans un rapport zfs list."""

import re
from collections import Counter, defaultdict
from dataclasses import replace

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
)
from labpilot.stockage.linux.stockage_linux_commun import (
    _ANCRAGE,
    _INACTIF,
    _INACTIFS,
    _identite_locale,
    _information,
)
from .stockage_zfs import (
    _GUID,
    _LIEN_POOL,
    _NOM_POOL,
    _entier_decimal,
    _nom_pool_valide,
    _relation_pool,
)


_COLONNES = (
    "name", "guid", "type", "used", "available", "referenced", "logicalused", "compressratio",
    "reservation", "refreservation", "quota", "refquota", "volsize",
)
_ARGUMENTS = ("list", "-H", "-p", "-t", "filesystem,volume", "-o", ",".join(_COLONNES))
_EXECUTABLES = tuple(f"{repertoire}/zfs" for repertoire in stockage_processus._REPERTOIRES_SYSTEME)
_SECTION = "zfs_datasets"
_METHODE = "zfs_list"
_METHODES = frozenset({_METHODE})
_ORIGINE = {**_ANCRAGE, "methode": _METHODE}
_TYPES = {"filesystem": "zfs_filesystem", "volume": "zfs_zvol"}
_COMPOSANT = r"[A-Za-z0-9_.: -]+"
_FACTEUR = re.compile(r"([0-9]{1,12})\.([0-9]{2})x?")
_PARENT = "parent_dataset"
_PREUVE = "hierarchie_meme_rapport"
_NON_DEMANDE = {"etat": "non_demande", "valeur": None}
_NON_APPLICABLE = {"etat": "non_applicable", "valeur": None}
_ATTENDU = RegleChamp(True, {"connu", "inconnu"}, _METHODES)


def _composants_dataset_valides(nom):
    racine, *composants = nom.split("/")
    return _nom_pool_valide(racine) and not {".", ".."}.intersection(composants)


# La grammaire ASCII rend la limite de 255 octets équivalente à celle en caractères.
_NOM_NATIF = FormatIdentifiant(rf"{_NOM_POOL.motif}(?:/{_COMPOSANT})*", 1, 255, _composants_dataset_valides)
_REFERENCE_DATASET = replace(_NOM_NATIF, valide=lambda nom: ":/" not in nom and _composants_dataset_valides(nom))


_RELATION = RegleRelation(
    {"confirmee": _METHODES, "non_resolue": _METHODES},
    {_METHODE: {_PREUVE}},
    exige_resolution=True,
    references_natives={(_ANCRAGE["source"], "zfs_filesystem"): _REFERENCE_DATASET},
)

# Colonne -> (groupe du contrat, champ, portée de mesure).
_MESURES = {
    "used": ("capacites", "capacite_utilisee_octets", "comptabilite_dataset_zfs"),
    "available": ("capacites", "capacite_disponible_octets", "espace_disponible_dataset_zfs"),
    "referenced": ("metriques", "espace_reference_octets", "espace_reference_dataset_zfs"),
    "logicalused": ("metriques", "espace_logique_utilise_octets", "espace_logique_dataset_zfs"),
    "compressratio": ("metriques", "ratio_compression_rapporte", "comptabilite_dataset_zfs"),
    "reservation": ("metriques", "reservation_octets", "comptabilite_dataset_zfs"),
    "refreservation": ("metriques", "reservation_reference_octets", "espace_reference_dataset_zfs"),
    "quota": ("metriques", "quota_octets", "comptabilite_dataset_zfs"),
    "refquota": ("metriques", "quota_reference_octets", "espace_reference_dataset_zfs"),
    "volsize": ("capacites", "capacite_provisionnee_octets", "provisionnement_zvol"),
}
_PORTEES = frozenset(portee for _, _, portee in _MESURES.values())


def _non_applicable(type_ressource, colonne):
    return ((type_ressource == "zfs_zvol" and colonne in {"quota", "refquota"})
            or (type_ressource == "zfs_filesystem" and colonne == "volsize"))


def _profil_ressource(type_ressource):
    champs = {**_INACTIFS, "relations": _ATTENDU,
              "utilisation_reelle": _INACTIF, "provisionnement_logique": _INACTIF}
    metriques = {}
    for colonne, (groupe, champ, portee) in _MESURES.items():
        regle = (
            RegleChamp(True, {"non_applicable"}, non_applicable=lambda identite, faits: True)
            if _non_applicable(type_ressource, colonne)
            else RegleChamp(True, {"connu", "inconnu"}, _METHODES, {portee})
        )
        (champs if groupe == "capacites" else metriques)[champ] = regle
    return ProfilRessource(_GUID, champs, relations={_PARENT: _RELATION, _LIEN_POOL: _relation_pool(_METHODES, _NOM_POOL)},
                           metriques=metriques, attributs={"nom": _ATTENDU})


_SECTIONS = {_SECTION: RegleSection(set(_TYPES.values()), _METHODES)}
_RESSOURCES = {type_: _profil_ressource(type_) for type_ in _TYPES.values()}
_DEMANDE = {_SECTION: frozenset()}
_DIAGNOSTICS = {
    **{code: RegleDiagnostic("erreur", True) for code in ("collecte_zfs_en_cours", "processus_zfs_residuel")},
    **{code: RegleDiagnostic("limitation", True) for code in (
        "avertissement_zfs_list", "identites_datasets_zfs_contradictoires",
    )},
    "nom_dataset_non_representable": RegleDiagnostic("limitation", True, {"champ"}),
    "mesure_dataset_invalide": RegleDiagnostic("limitation", True, {"champ"}),
    "propriete_dataset_inattendue": RegleDiagnostic("limitation", True, {"ressource"}),
    "refreservation_zfs_automatique": RegleDiagnostic("information", False, {"champ"}),
    "parent_dataset_non_representable": RegleDiagnostic("limitation", True, {"champ"}),
}


def _collecter_datasets_zfs(*, budget: BudgetStockage | None = None):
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
        if re.search(rb"(?im)^[ \t]*(?:zfs: |bad property list: )?"
                     rb"(?:invalid|unknown|unrecognized|illegal) (?:option|property|column)\b", stderr):
            return None, "format_non_supporte"
        return None, "echec_commande"
    if stdout == b"no datasets available\n" and not stderr:
        return None, "format_non_supporte"
    diagnostic = "permissions_insuffisantes" if permission else "avertissement_zfs_list" if stderr else None
    return stdout, diagnostic


def _indexer_datasets(stdout):
    lignes = {}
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
        if len(colonnes) != len(_COLONNES):
            rejets += 1
            continue
        nom, texte_guid, genre, *mesures = colonnes
        entier_guid = _entier_decimal(texte_guid, 20, 2**64 - 1)
        if entier_guid is None or not _NOM_NATIF.accepte(nom):
            rejets += 1
            continue
        guid = str(entier_guid)
        occurrences[guid] += 1
        guids_par_nom[nom].add(guid)
        donnees = (nom, genre, mesures)
        if guid in lignes and lignes[guid] != donnees:
            contradictoires.add(guid)
        lignes[guid] = donnees
    for guids in guids_par_nom.values():
        if len(guids) > 1:
            contradictoires.update(guids)
    for guid, (nom, genre, _) in tuple(lignes.items()):
        if guid in contradictoires or genre not in _TYPES or (genre == "volume" and "/" not in nom):
            del lignes[guid]
            rejets += occurrences[guid]
    return lignes, rejets, bool(contradictoires)


def _lire_mesure(colonne, texte, type_ressource):
    if _non_applicable(type_ressource, colonne):
        return _NON_APPLICABLE, "propriete_dataset_inattendue" if texte != "-" else None
    if texte == "-":
        return None, None
    if colonne == "compressratio":
        # -p produit un décimal sans suffixe. Accepter aussi la notation native avec x.
        facteur = _FACTEUR.fullmatch(texte)
        if facteur and 1 <= int(facteur[1]) * 100 + int(facteur[2]) <= (2**53 - 1) // 100:
            return f"{facteur[1]}.{facteur[2]}", None
        return None, "mesure_dataset_invalide"
    if colonne == "refreservation" and texte == "auto" and type_ressource == "zfs_zvol":
        return None, "refreservation_zfs_automatique"
    if texte == "none" and colonne in {"quota", "refquota", "reservation", "refreservation"}:
        valeur = 0
    else:
        valeur = _entier_decimal(texte, 39, CAPACITE_MAX)
    if valeur is None or (colonne == "volsize" and valeur == 0):
        return None, "mesure_dataset_invalide"
    if colonne in {"quota", "refquota"}:
        # OpenZFS émet 0 en mode -p pour un quota désactivé.
        valeur = {"mode": "borne", "octets": valeur} if valeur else {"mode": "illimite"}
    return valeur, None


def _relations(nom, identites_par_nom):
    parent, separateur, _ = nom.rpartition("/")
    if not separateur:
        return _information([], _ORIGINE), None
    identite = identites_par_nom.get(parent)
    # Seuls les ancêtres dont l’identité a été validée prouvent une incompatibilité.
    ancetre = parent
    while ancetre:
        if identites_par_nom.get(ancetre, {}).get("type_ressource") == "zfs_zvol":
            identite = None
            break
        ancetre = ancetre.rpartition("/")[0]
    if identite:
        lien = {"type": _PARENT, "etat": "confirmee", "cible": identite,
                "provenance": {**_ORIGINE, "preuve": _PREUVE}}
    elif _REFERENCE_DATASET.accepte(parent):
        lien = {"type": _PARENT, "etat": "non_resolue",
                "cible": {"reference_native": parent, "type_ressource": "zfs_filesystem"},
                "provenance": _ORIGINE}
    else:
        return _information(None, _ORIGINE), "parent_dataset_non_representable"
    return _information([lien], _ORIGINE), None


def _ressource_dataset(nom, identite, mesures, identites_par_nom):
    incidents = set()
    # Respecter la limite descriptive et la protection du contrat contre les chemins techniques.
    nom_public = nom if len(nom) <= 128 and ":/" not in nom else None
    if nom_public is None:
        incidents.add(("nom_dataset_non_representable", "attributs.nom"))
    relations, code = _relations(nom, identites_par_nom)
    if code:
        incidents.add((code, "relations"))
    ressource = {
        "identite": identite, "capacites": {}, "metriques": {}, "relations": relations,
        "attributs": {"nom": _information(nom_public, _ORIGINE)},
        **dict.fromkeys(_INACTIFS, _NON_DEMANDE),
        "occupation": dict.fromkeys(("utilisation_reelle", "provisionnement_logique"), _NON_DEMANDE),
    }
    for colonne, texte in zip(_COLONNES[3:], mesures, strict=True):
        groupe, champ, portee = _MESURES[colonne]
        valeur, code = _lire_mesure(colonne, texte, identite["type_ressource"])
        if code:
            cible = f"metriques.{champ}" if groupe == "metriques" else champ
            incidents.add((code, None if valeur is _NON_APPLICABLE else cible))
        provenance = {
            **_ORIGINE, "observation": "zfs-list-1",
            "perimetre_mesure": {"ressource": identite, "portee": portee, "nature": "logique"},
        }
        ressource[groupe][champ] = _NON_APPLICABLE if valeur is _NON_APPLICABLE else _information(valeur, provenance)
    return ressource, incidents


def _inventaire_datasets_zfs(*, budget: BudgetStockage | None = None):
    sections, diagnostics, _ = _projeter_rapport(*_collecter_datasets_zfs(budget=budget))
    return sections, diagnostics


def _projeter_rapport(stdout, code):
    diagnostics = [{"section": _SECTION, "code": code}] if code else []
    if stdout is None:
        return {_SECTION: {"etat": "indisponible", "ressources": None,
                           "couverture": "inconnue", "nombre_rejets": 0}}, diagnostics, {}
    lignes, rejets, contradictoires = _indexer_datasets(stdout)
    if rejets:
        diagnostics.append({"section": _SECTION, "code": "lignes_rejetees", "nombre": rejets})
    if contradictoires:
        diagnostics.append({"section": _SECTION, "code": "identites_datasets_zfs_contradictoires"})
    identites = {nom: _identite_locale(_TYPES[genre], guid) for guid, (nom, genre, _) in lignes.items()}
    ressources = []
    for nom, _, mesures in lignes.values():
        ressource, incidents = _ressource_dataset(nom, identites[nom], mesures, identites)
        ressources.append(ressource)
        diagnostics.extend({"section": _SECTION, "code": incident, "ressource": identites[nom],
                            **({"champ": champ} if champ else {})}
                           for incident, champ in incidents)
    noms = {identite["identifiant_natif"]: nom for nom, identite in identites.items()}
    couverture = "limitee" if rejets or code == "permissions_insuffisantes" else "inconnue" if code else "complete"
    if couverture == "limitee":
        diagnostics.append({"section": _SECTION, "code": "couverture_limitee"})
    etat = "connu"
    if not ressources and not rejets and code:
        etat, ressources = "inconnu", None
    return {_SECTION: {"etat": etat, "ressources": ressources, "couverture": couverture,
                       "nombre_rejets": rejets}}, diagnostics, noms
