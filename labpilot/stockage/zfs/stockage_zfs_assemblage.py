"""Assemblage des rapports ZFS successifs du stockage local."""

from collections import defaultdict

from labpilot.stockage import stockage_processus
from labpilot.stockage.zfs import stockage_zfs, stockage_zfs_datasets, stockage_zfs_topologie
from labpilot.stockage.stockage_budget import BudgetStockage
from labpilot.stockage.stockage_contrats import RegleDiagnostic
from labpilot.stockage.linux.stockage_linux_commun import _information, _rapport_avec_budget
from .stockage_zfs import _LIEN_POOL


_CONFLIT = "rapports_zfs_identites_contradictoires"
_DIAGNOSTICS = {_CONFLIT: RegleDiagnostic("limitation", True)}
_COLLECTEURS = (stockage_zfs, stockage_zfs_datasets, stockage_zfs_topologie)


def _identites_ambigues(identites, identites_rejetees):
    guids_par_nom = defaultdict(set)
    noms_par_guid = defaultdict(set)
    for nom, guid in identites:
        guids_par_nom[nom].add(guid)
        noms_par_guid[guid].add(nom)

    noms_rejetes = {nom for nom, _ in identites_rejetees}
    guids_rejetes = {guid for _, guid in identites_rejetees}
    # Une collision sur un GUID invalide aussi chacun des noms associés.
    return {
        (nom, guid) for nom, guid in identites
        if len(guids_par_nom[nom]) > 1 or len(noms_par_guid[guid]) > 1
        or nom in noms_rejetes or guid in guids_rejetes
    }


def _ajouter_lien_pool(ressource, cible, reference, provenance):
    if cible is None:
        etat = "non_resolue"
        cible = {"type_ressource": "zfs_pool", "reference_native": reference}
    else:
        etat = "declaree"
    relations = ressource["relations"]
    liens = relations["valeur"] or []
    ajout = {"type": _LIEN_POOL, "etat": etat, "cible": cible, "provenance": provenance}
    nouvelles_relations = _information([*liens, ajout], relations.get("provenance", provenance))
    if relations["etat"] == "inconnu" or relations.get("completude") == "partielle":
        nouvelles_relations["completude"] = "partielle"
    ressource["relations"] = nouvelles_relations


def _rapprocher_pools(pools, datasets, vdevs, diagnostics):
    sections_pools, _, (identites_list, rejets_list) = pools
    sections_datasets, _, noms_datasets = datasets
    sections_vdevs, _, (identites_status, rejets_status, rattachements) = vdevs
    section_pools = stockage_zfs._SECTION
    section_vdevs = stockage_zfs_topologie._SECTION
    ambigus = _identites_ambigues(identites_list | identites_status, rejets_list | rejets_status)
    noms_ambigus = {nom for nom, _ in ambigus}
    guids_ambigus = {guid for _, guid in ambigus}
    for section, identites, rejets in (
        (section_pools, identites_list, rejets_list), (section_vdevs, identites_status, rejets_status),
    ):
        rejet_concerne = any(nom in noms_ambigus or guid in guids_ambigus for nom, guid in rejets)
        if ambigus & identites or rejet_concerne:
            diagnostics.append({"section": section, "code": _CONFLIT})

    pools_publies = {
        ressource["identite"]["identifiant_natif"]: ressource["identite"]
        for ressource in sections_pools[section_pools]["ressources"] or []
    }
    cibles_par_nom = {
        nom: pools_publies[guid] for nom, guid in identites_list - ambigus
        if guid != "0" and guid in pools_publies
    }
    for ressource in sections_datasets[stockage_zfs_datasets._SECTION]["ressources"] or []:
        guid = ressource["identite"]["identifiant_natif"]
        racine = noms_datasets[guid].partition("/")[0]
        cible = cibles_par_nom.get(racine) if guid != "0" else None
        _ajouter_lien_pool(ressource, cible, racine, stockage_zfs_datasets._ORIGINE)

    for ressource in sections_vdevs[section_vdevs]["ressources"] or []:
        nom, guid = rattachements[ressource["identite"]["identifiant_natif"]]
        cible = cibles_par_nom.get(nom) if (nom, guid) in identites_list else None
        _ajouter_lien_pool(ressource, cible, guid, stockage_zfs_topologie._ORIGINE)


def _collecter_rapports_sous_verrou(*, budget: BudgetStockage | None = None):
    if budget is not None:
        return tuple(_rapport_avec_budget(budget, c._collecter_sous_verrou) for c in _COLLECTEURS), None
    return tuple(collecteur._collecter_sous_verrou() for collecteur in _COLLECTEURS), None


def _inventaire_zfs(*, budget: BudgetStockage | None = None):
    """Les causes internes du budget restent à traduire avant projection publique."""
    rapports, code = stockage_processus._collecter_zfs(_collecter_rapports_sous_verrou, budget=budget)
    if rapports is None:
        rapports = ((None, code),) * len(_COLLECTEURS)

    projections = tuple(
        collecteur._projeter_rapport(*rapport)
        for collecteur, rapport in zip(_COLLECTEURS, rapports, strict=True)
    )
    sections = {}
    diagnostics = []
    for sections_rapport, diagnostics_rapport, _ in projections:
        sections.update(sections_rapport)
        diagnostics.extend(diagnostics_rapport)
    _rapprocher_pools(*projections, diagnostics)
    return sections, diagnostics
