"""Orchestration des collecteurs du stockage Linux visible par LabPilot."""

from time import monotonic
from types import MappingProxyType

from . import stockage_blocs, stockage_lvm, stockage_montages, stockage_zfs_assemblage
from .stockage_contrats import _DIAGNOSTICS as _DIAGNOSTICS_CONTRAT
from .stockage_contrats import FormatIdentifiant, ProfilCollecte, construire_resultat_stockage
from .stockage_linux_commun import _ANCRAGE, _DIAGNOSTICS_EXECUTION
from .stockage_smart_assemblage import SimulationSmart, assembler_smart, profil_avec_smart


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


_PROFIL_BLOCS, _DEMANDE_BLOCS = _composer_profil(stockage_blocs)
_PROFIL_LOCAL, _DEMANDE_LOCALE = _composer_profil(
    stockage_blocs, stockage_montages, stockage_lvm, *stockage_zfs_assemblage._COLLECTEURS,
    diagnostics_assemblage=stockage_zfs_assemblage._DIAGNOSTICS,
)


_PROFIL_LOCAL_SMART = profil_avec_smart(_PROFIL_LOCAL)
_BUDGET_STOCKAGE = 18.0


def etat_blocs_locaux() -> dict:
    """Observe les blocs visibles. MAJ:MIN identifie un bloc seulement dans cette collecte."""
    sections, diagnostics = stockage_blocs._inventaire_blocs()
    return construire_resultat_stockage(_PROFIL_BLOCS, dict(_PERIMETRE), _DEMANDE_BLOCS, sections, diagnostics)


def etat_stockage_local() -> dict:
    """Observe les blocs, les montages, les systèmes de fichiers, LVM et ZFS visibles par LabPilot."""
    return _etat_stockage_local()


def _etat_stockage_local_simule(*, smart_demande=False, simulation_smart: SimulationSmart | None = None):
    """Point d'entrée interne réservé à l'intégration avec des dépendances simulées."""
    if type(smart_demande) is not bool:
        raise ValueError("Demande SMART invalide.")
    if not smart_demande:
        return etat_stockage_local()
    if type(simulation_smart) is not SimulationSmart or simulation_smart.autorisee is not True:
        raise ValueError("Simulation SMART non autorisée.")
    if not callable(simulation_smart.executer_processus) or not callable(simulation_smart.lire_indice_hote):
        raise ValueError("Dépendances de simulation SMART manquantes.")
    return _etat_stockage_local(simulation_smart)


def _etat_stockage_local(simulation_smart=None):
    if simulation_smart is None:
        sections, diagnostics = stockage_blocs._inventaire_blocs()
    else:
        heure_limite = monotonic() + _BUDGET_STOCKAGE
        sections, diagnostics, observations = stockage_blocs._observer_blocs(inclure_observations=True)
    blocs = {bloc["identite"]["identifiant_natif"]: bloc for bloc in sections["blocs"]["ressources"] or []}
    montages, diagnostics_montages = stockage_montages._inventaire_montages(blocs)
    lvm, diagnostics_lvm = stockage_lvm._inventaire_lvm(blocs)
    zfs, diagnostics_zfs = stockage_zfs_assemblage._inventaire_zfs()
    profil = _PROFIL_LOCAL
    couverture_smart = None
    if simulation_smart is not None:
        profil = _PROFIL_LOCAL_SMART
        couverture_smart, diagnostics_smart = assembler_smart(
            sections["blocs"], blocs, observations, simulation_smart, heure_limite=heure_limite, horloge=monotonic,
        )
        diagnostics = diagnostics + diagnostics_smart
    return construire_resultat_stockage(
        profil, dict(_PERIMETRE), _DEMANDE_LOCALE, {**sections, **montages, **lvm, **zfs},
        diagnostics + diagnostics_montages + diagnostics_lvm + diagnostics_zfs, couverture_smart=couverture_smart,
    )
