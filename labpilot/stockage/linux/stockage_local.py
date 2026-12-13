"""Orchestration des collecteurs du stockage Linux visible par LabPilot."""

from inspect import getattr_static
from time import monotonic
from types import MappingProxyType

from labpilot.stockage.linux import stockage_blocs, stockage_lvm, stockage_montages
from labpilot.stockage.zfs import stockage_zfs_assemblage
from labpilot.stockage.stockage_budget import AcquisitionInterdite, BudgetStockage
from labpilot.stockage.stockage_contrats import _DIAGNOSTICS as _DIAGNOSTICS_CONTRAT
from labpilot.stockage.stockage_contrats import FormatIdentifiant, ProfilCollecte, RegleDiagnostic, construire_resultat_stockage
from .stockage_linux_commun import _ANCRAGE, _DIAGNOSTICS_EXECUTION, _InterdictionAvecCause
from labpilot.stockage.smart.stockage_smart_assemblage import SimulationSmart, assembler_smart, profil_avec_smart


_PERIMETRE = MappingProxyType({
    **_ANCRAGE, "portee": "vue_processus", "visibilite": "cible", "visibilite_demandee": "cible",
})


def _fusionner_definitions(categorie, *tables):
    definitions = {}
    for table in tables:
        for nom, regle in table.items():
            if nom in definitions:
                if definitions[nom] != regle:
                    raise ValueError(f"Définitions contradictoires pour {categorie} de stockage Linux {nom!r}.")
            else:
                definitions[nom] = regle
    return definitions


def _composer_profil(*collecteurs, diagnostics_assemblage=None):
    sections = _fusionner_definitions("la section", *(c._SECTIONS for c in collecteurs))
    types = _fusionner_definitions("le type", *(c._RESSOURCES for c in collecteurs))
    diagnostics = _fusionner_definitions(
        "le diagnostic", _DIAGNOSTICS_EXECUTION, *(c._DIAGNOSTICS for c in collecteurs), diagnostics_assemblage or {},
    )
    # Le contrat applique ses diagnostics intégrés en dernier à la sortie.
    _fusionner_definitions("le diagnostic", _DIAGNOSTICS_CONTRAT, diagnostics)
    demande = _fusionner_definitions("la demande", *(c._DEMANDE for c in collecteurs))
    methodes = frozenset().union(*(c._METHODES for c in collecteurs))
    portees = frozenset({"vue_processus"}).union(*(c._PORTEES for c in collecteurs))
    profil = ProfilCollecte(
        _ANCRAGE["source"], sections, types, methodes, portees,
        FormatIdentifiant(r"[a-z_]+", 1, 32), FormatIdentifiant(r"[A-Za-z0-9_.+:!\-]+", 1, 128),
        FormatIdentifiant(r"[a-z0-9_-]+", 1, 32), diagnostics,
    )
    return profil, MappingProxyType(demande)


_DIAGNOSTICS_BUDGET = dict.fromkeys((
    "budget_global_temps_epuise", "budget_global_volume_epuise", "reserve_nettoyage_insuffisante",
), RegleDiagnostic("erreur", True))
_RESIDUELS = {
    **dict.fromkeys(stockage_lvm._SECTIONS, "processus_lvm_residuel"),
    **{c._SECTION: "processus_zfs_residuel" for c in stockage_zfs_assemblage._COLLECTEURS},
}

_PROFIL_BLOCS, _DEMANDE_BLOCS = _composer_profil(stockage_blocs)
_PROFIL_LOCAL, _DEMANDE_LOCALE = _composer_profil(
    stockage_blocs, stockage_montages, stockage_lvm, *stockage_zfs_assemblage._COLLECTEURS,
    diagnostics_assemblage=_fusionner_definitions(
        "le diagnostic", stockage_zfs_assemblage._DIAGNOSTICS, _DIAGNOSTICS_BUDGET,
        {"acquisition_interdite": RegleDiagnostic("erreur", True, {"section", "ressource"})},
    ),
)


_PROFIL_LOCAL_SMART = profil_avec_smart(_PROFIL_LOCAL)

# Ces erreurs du lanceur perdent leur cible disque lors de la projection en section.
_ERREURS_SMART_SECTION = {"format_non_supporte", "delai_depasse", "sortie_trop_grande", "echec_commande"}


def _diagnostics_publics(sections, diagnostics, smart=()):
    """Traduire les causes observées sans déduire une erreur du solde final."""
    resultat = []
    globaux = set()
    origines = {}

    def verifier(diagnostic):
        if (type(diagnostic) is not dict or type(diagnostic.get("section")) is not str
                or type(diagnostic.get("code")) is not str):
            raise ValueError("Diagnostic de stockage invalide.")
        if "ressource" in diagnostic:
            cible = diagnostic["ressource"]
            if type(cible) is not dict or any(type(v) is not str for v in cible.values()):
                raise ValueError("Cible de diagnostic invalide.")

    def ajouter(diagnostic, origine):
        section, code = diagnostic["section"], diagnostic["code"]
        cle = None
        if diagnostic.keys() == {"section", "code"}:
            if code in _DIAGNOSTICS_BUDGET:
                if (section, code) in globaux:
                    return
                globaux.add((section, code))
            elif section == "blocs" and (code in _ERREURS_SMART_SECTION or code == "smart_budget_collecte"):
                # L'expiration locale peut aussi être signalée par le bilan SMART.
                cle = section, code
        elif (section == "systemes_fichiers" and code == "mesure_budget_epuise"
              and diagnostic.keys() == {"section", "code", "ressource"}):
            # Plusieurs refus de budget peuvent concerner la même sonde.
            cle = section, code, frozenset(diagnostic["ressource"].items())
        if cle is not None:
            # Seules les origines distinctes qui convergent sont consolidées.
            # Un doublon de même origine doit encore être refusé par le contrat.
            sources = origines.setdefault(cle, set())
            collision = bool(sources) and origine not in sources
            sources.add(origine)
            if collision:
                return
        resultat.append(diagnostic)

    for diagnostic in diagnostics:
        interdiction = type(diagnostic) is dict and isinstance(diagnostic.get("code"), _InterdictionAvecCause)
        if interdiction:
            diagnostic = {**diagnostic, "code": diagnostic["code"].cause}
        verifier(diagnostic)
        section, code = diagnostic["section"], diagnostic["code"]
        if (interdiction or code == "acquisition_interdite") and "ressource" in diagnostic and section != "systemes_fichiers":
            raise ValueError("Cible d'interdiction invalide.")
        if interdiction:
            ajouter({**diagnostic, "code": "acquisition_interdite"}, "acquisition_interdite")
        if code == "processus_residuel" and section in _RESIDUELS:
            diagnostic = {**diagnostic, "code": _RESIDUELS[section]}
        elif section == "systemes_fichiers" and "ressource" in diagnostic:
            if code in _DIAGNOSTICS_BUDGET:
                ajouter({"section": section, "code": code}, code)
            if code in _DIAGNOSTICS_BUDGET or code == "mesure_reserve_insuffisante":
                diagnostic = {**diagnostic, "code": "mesure_budget_epuise"}
        ajouter(diagnostic, code)

    for diagnostic in smart:
        verifier(diagnostic)
        code = diagnostic["code"]
        origine = code
        if diagnostic["section"] != "blocs" or code == "acquisition_interdite":
            raise ValueError("Section SMART invalide.")
        if code == "processus_residuel":
            diagnostic = {**diagnostic, "code": "processus_smart_residuel"}
        elif code in _DIAGNOSTICS_BUDGET or code in _ERREURS_SMART_SECTION or code == "budget_epuise":
            # Ces causes ont une cible publique de section. Vérifier la cible interne avant retrait.
            if "ressource" in diagnostic and not any(
                bloc["identite"] == diagnostic["ressource"] for bloc in sections["blocs"]["ressources"] or []
            ):
                raise ValueError("Cible SMART invalide.")
            diagnostic = diagnostic.copy()
            if "ressource" in diagnostic:
                origine = code, frozenset(diagnostic.pop("ressource").items())
            if code == "budget_epuise":
                diagnostic["code"] = "smart_budget_collecte"
        ajouter(diagnostic, origine)
    return resultat


def etat_blocs_locaux() -> dict:
    """Observe les blocs visibles. MAJ:MIN identifie un bloc seulement dans cette collecte."""
    sections, diagnostics = stockage_blocs._inventaire_blocs()
    return construire_resultat_stockage(_PROFIL_BLOCS, dict(_PERIMETRE), _DEMANDE_BLOCS, sections, diagnostics)


def etat_stockage_local() -> dict:
    """Observe blocs, montages, systèmes de fichiers, LVM et ZFS sous un budget commun.

    Chaque appel dispose de son propre budget. Les observations déjà validées
    sont conservées si une acquisition ultérieure est refusée. SMART reste exclu.
    """
    return _etat_stockage_local()


def _etat_stockage_local_simule(*, smart_demande=False, simulation_smart: SimulationSmart | None = None):
    """Point d'entrée interne réservé à l'intégration avec des dépendances simulées."""
    if type(smart_demande) is not bool:
        raise ValueError("Demande SMART invalide.")
    if not smart_demande:
        return etat_stockage_local()
    if type(simulation_smart) is not SimulationSmart or simulation_smart.autorisee is not True:
        raise ValueError("Simulation SMART non autorisée.")
    fournisseurs = (simulation_smart.acces_sysfs, simulation_smart.lire_indice_hote)
    if not callable(simulation_smart.executer_processus) or not all(
        callable(getattr_static(fournisseur, "acquerir_borne", None)) for fournisseur in fournisseurs
    ):
        raise ValueError("Dépendances de simulation SMART manquantes.")
    return _etat_stockage_local(simulation_smart)


def _etat_stockage_local(simulation_smart=None):
    budget = BudgetStockage.creer(horloge=monotonic)
    sections, diagnostics, observations = {}, [], ()
    profil = _PROFIL_LOCAL_SMART if simulation_smart is not None else _PROFIL_LOCAL
    couverture_smart = None
    diagnostics_smart = []
    try:
        budget.verifier_integrite()
        if simulation_smart is None:
            sections, diagnostics = stockage_blocs._inventaire_blocs(budget=budget)
        else:
            sections, diagnostics, observations = stockage_blocs._observer_blocs(inclure_observations=True, budget=budget)
        blocs = {bloc["identite"]["identifiant_natif"]: bloc for bloc in sections["blocs"]["ressources"] or []}
        for collecter, args in (
            (stockage_montages._inventaire_montages, (blocs,)),
            (stockage_lvm._inventaire_lvm, (blocs,)),
            (stockage_zfs_assemblage._inventaire_zfs, ()),
        ):
            budget.verifier_integrite()
            inventaire, causes = collecter(*args, budget=budget)
            sections.update(inventaire)
            diagnostics.extend(causes)
        if simulation_smart is not None:
            budget.verifier_integrite()
            couverture_smart, diagnostics_smart = assembler_smart(
                sections["blocs"], blocs, observations, simulation_smart, budget=budget,
            )
    except AcquisitionInterdite:
        budget.signaler_violation(volume_inconnu=False)
        for nom in _DEMANDE_LOCALE.keys() - sections.keys():
            sections[nom] = {"etat": "indisponible", "ressources": None, "nombre_rejets": 0, "couverture": "inconnue"}
            diagnostics.append({"section": nom, "code": "acquisition_interdite"})
        if simulation_smart is not None:
            candidats = sum(b.type_natif in {"disk", None} for b in observations)
            inventaire = sections["blocs"]
            vide = not candidats and inventaire["etat"] == "connu" and inventaire["couverture"] == "complete"
            if candidats:
                diagnostics.append({"section": "blocs", "code": "acquisition_interdite"})
            couverture_smart = {
                "candidats": candidats, "eligibles": 0, "tentatives": 0, "observations_exploitables": 0,
                "couverture": "complete" if vide else "inconnue",
                "motifs": [] if vide else ["eligibilite_indeterminee"],
            }
    diagnostics = _diagnostics_publics(sections, diagnostics, diagnostics_smart)
    # Un retour normal de la dernière famille peut suivre une interdiction tardive.
    # Le rattachement de la violation à une section est une convention et ne prouve pas son origine.
    # Ne pas réévaluer les échéances, le volume ni les observations déjà validées.
    try:
        budget.verifier_integrite()
    except AcquisitionInterdite:
        if not any(d["code"] in {"acquisition_interdite", "violation_fournisseur_smart"} for d in diagnostics):
            section = "blocs" if simulation_smart is not None else "zfs_vdevs"
            diagnostics.append({"section": section, "code": "acquisition_interdite"})
    return construire_resultat_stockage(
        profil, dict(_PERIMETRE), _DEMANDE_LOCALE, sections, diagnostics, couverture_smart=couverture_smart,
    )
