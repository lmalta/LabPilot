"""Orchestration des collecteurs du stockage Linux visible par LabPilot."""

from types import MappingProxyType

from . import stockage_blocs, stockage_lvm, stockage_montages, stockage_zfs_assemblage
from .stockage_contrats import _DIAGNOSTICS as _DIAGNOSTICS_CONTRAT
from .stockage_contrats import FormatIdentifiant, ProfilCollecte, construire_resultat_stockage
from .stockage_linux_commun import _ANCRAGE, _DIAGNOSTICS_EXECUTION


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


def etat_blocs_locaux() -> dict:
    """Observe les blocs visibles. MAJ:MIN identifie un bloc seulement dans cette collecte."""
    sections, diagnostics = stockage_blocs._inventaire_blocs()
    return construire_resultat_stockage(_PROFIL_BLOCS, dict(_PERIMETRE), _DEMANDE_BLOCS, sections, diagnostics)


def etat_stockage_local() -> dict:
    """Observe les blocs, les montages, les systèmes de fichiers, LVM et ZFS visibles par LabPilot."""
    sections, diagnostics = stockage_blocs._inventaire_blocs()
    blocs = {bloc["identite"]["identifiant_natif"]: bloc for bloc in sections["blocs"]["ressources"] or []}
    montages, diagnostics_montages = stockage_montages._inventaire_montages(blocs)
    lvm, diagnostics_lvm = stockage_lvm._inventaire_lvm(blocs)
    zfs, diagnostics_zfs = stockage_zfs_assemblage._inventaire_zfs()
    return construire_resultat_stockage(
        _PROFIL_LOCAL, dict(_PERIMETRE), _DEMANDE_LOCALE, {**sections, **montages, **lvm, **zfs},
        diagnostics + diagnostics_montages + diagnostics_lvm + diagnostics_zfs,
    )
