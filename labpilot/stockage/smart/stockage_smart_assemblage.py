"""Raccordement SMART ATA à la vue Linux, avec dépendances de simulation explicites."""

from collections.abc import Callable
from dataclasses import dataclass, replace

from labpilot.stockage.smart import stockage_smart_collecte as collecte
from labpilot.stockage.stockage_budget import AcquisitionInterdite, BudgetStockage
from labpilot.stockage.stockage_contrats import RegleDiagnostic
from .stockage_smart import EtatEligibilite, identifier_smart
from .stockage_smart_budget import BudgetSmart, BudgetSmartEpuise, _DUREE_SMART, consultation_bornee
from .stockage_smart_contrats import ProfilSmart, observation_exploitable
from .stockage_smart_hote import LireIndiceHote
from .stockage_smart_normalisation import MotifNormalisationAta, normaliser_smart_ata
from .stockage_smart_rapport import CodeSmart, LectureSmart, OrigineVerdictAta


_PROFIL_ATA = ProfilSmart(frozenset({"ata"}))
_CODES_NORMALISATION = {
    CodeSmart.RETOUR_INCOHERENT: "smart_rapport_contradictoire",
    MotifNormalisationAta.COMMANDE_OU_SOMME_CONTROLE: "smart_commande_ou_somme_controle",
}
_CODE_ORIGINE_INDETERMINEE = "smart_origine_verdict_indeterminee"
_DIAGNOSTICS = {
    **dict.fromkeys(
        (*_CODES_NORMALISATION.values(), _CODE_ORIGINE_INDETERMINEE),
        RegleDiagnostic("limitation", True, {"ressource"}),
    ),
    "smart_bloc_exclu": RegleDiagnostic("information", False, {"ressource"}),
    "smart_technologie_non_demandee": RegleDiagnostic("information", False, {"ressource"}),
    "smart_bloc_indetermine": RegleDiagnostic("limitation", True, {"ressource"}),
    "smart_budget_eligibilite": RegleDiagnostic("limitation", True),
    "smart_budget_collecte": RegleDiagnostic("limitation", True),
    "violation_fournisseur_smart": RegleDiagnostic("erreur", True, {"section", "ressource"}),
    "processus_smart_residuel": RegleDiagnostic("limitation", True, {"section", "ressource"}),
}
_CODES_ELIGIBILITE = {
    EtatEligibilite.EXCLU: "smart_bloc_exclu",
    EtatEligibilite.NON_DEMANDE: "smart_technologie_non_demandee",
    EtatEligibilite.INDETERMINE: "smart_bloc_indetermine",
}
_CODES_BUDGET = {CodeSmart.BUDGET_EPUISE, CodeSmart.IDENTITE_FINALE_INCOMPLETE}


@dataclass(frozen=True)
class SimulationSmart:
    """Dépendances internes obligatoires. Aucun accès Linux ou lanceur par défaut."""

    acces_sysfs: object
    lire_indice_hote: LireIndiceHote
    executer_processus: Callable
    autorisee: bool = False
    attestation_physique: bool = False


def profil_avec_smart(profil):
    for code, regle in _DIAGNOSTICS.items():
        if code in profil.diagnostics and profil.diagnostics[code] != regle:
            raise ValueError("Définitions contradictoires pour un diagnostic SMART.")
    blocs = profil.sections["blocs"]
    methodes = {"smartctl_ata"}
    return replace(
        profil, types={**profil.types, "bloc": replace(profil.types["bloc"], smart=_PROFIL_ATA)},
        sections={**profil.sections, "blocs": replace(blocs, methodes=blocs.methodes | methodes)},
        methodes=profil.methodes | methodes, portees=profil.portees | {"smart_physique"},
        diagnostics={**profil.diagnostics, **_DIAGNOSTICS},
    )


def _eligibles(candidats, blocs, simulation, budget, diagnostics):
    eligibles = []
    incertaine = False
    for candidat in candidats:
        try:
            with consultation_bornee(budget):
                resultat = identifier_smart(candidat, acces=simulation.acces_sysfs, budget=budget)
        except AcquisitionInterdite:
            diagnostics.append({"section": "blocs", "code": "violation_fournisseur_smart"})
            return eligibles, True
        except BudgetSmartEpuise as erreur:
            if budget.racine is not None and erreur.code != "budget_epuise":
                diagnostics.append({"section": "blocs", "code": erreur.code})
            diagnostics.append({"section": "blocs", "code": "smart_budget_eligibilite"})
            return eligibles, True
        if resultat.etat == EtatEligibilite.ELIGIBLE:
            eligibles.append(resultat.identite)
        else:
            diagnostics.append({
                "section": "blocs", "code": _CODES_ELIGIBILITE[resultat.etat],
                "ressource": blocs[candidat.maj_min]["identite"],
            })
            incertaine |= resultat.etat == EtatEligibilite.INDETERMINE
    return eligibles, incertaine


def _lire_eligibles(eligibles, blocs, simulation, budget, diagnostics):
    resultat = collecte.collecter_smart_ata(
        tuple(eligibles), acces_sysfs=simulation.acces_sysfs, lire_indice_hote=simulation.lire_indice_hote,
        executer_processus=simulation.executer_processus, attestation_physique=simulation.attestation_physique,
        budget=budget,
    )
    # Le contrôle de famille peut aussi refuser avant l'appel au lanceur.
    causes = list(resultat.causes)
    if resultat.code == CodeSmart.PROCESSUS_RESIDUEL:
        causes.append((None, "processus_residuel"))
    for identite, lecture in zip(eligibles, resultat.lectures):
        if lecture.code == CodeSmart.PROCESSUS_RESIDUEL:
            causes.append((identite.bloc.maj_min, "processus_residuel"))
    for cible, cause in causes:
        diagnostic = {"section": "blocs", "code": cause}
        if cible is not None:
            diagnostic["ressource"] = blocs[cible]["identite"]
        if diagnostic not in diagnostics:
            diagnostics.append(diagnostic)
    selection = eligibles[:collecte._MAX_DISQUES]
    if resultat.code is not None:
        if resultat.lectures or resultat.tentatives:
            raise ValueError("Échec global SMART et tentatives contradictoires.")
        lectures = (LectureSmart(resultat.code),) * len(selection)
    else:
        lectures = resultat.lectures

    exploitables = 0
    empechee = False
    for numero, (identite, lecture) in enumerate(zip(selection, lectures, strict=True), start=1):
        bloc = blocs[identite.bloc.maj_min]
        normalisation = normaliser_smart_ata(
            lecture, identite_bloc=bloc["identite"], profil=_PROFIL_ATA, observation=f"smart-{numero}",
        )
        bloc["smart"] = normalisation.smart
        code = _CODES_NORMALISATION.get(normalisation.motif)
        if code is None and normalisation.origine_verdict is OrigineVerdictAta.INDETERMINEE:
            code = _CODE_ORIGINE_INDETERMINEE
        if code is not None:
            diagnostics.append({"section": "blocs", "code": code, "ressource": bloc["identite"]})
        exploitable = observation_exploitable(normalisation.smart)
        exploitables += exploitable
        empechee |= not exploitable and lecture.code not in _CODES_BUDGET
    budget_epuise = any(lecture.code in _CODES_BUDGET for lecture in lectures)
    return resultat.tentatives, exploitables, budget_epuise, empechee


def assembler_smart(section, blocs, observations, simulation, *, heure_limite=None, horloge=None,
                    budget: BudgetStockage | None = None):
    """Enrichit uniquement les ressources blocs de cette observation."""
    if budget is None:
        budget = BudgetSmart(min(heure_limite, horloge() + _DUREE_SMART), horloge)
    else:
        if heure_limite is not None or horloge is not None:
            raise ValueError("Échéances SMART concurrentes.")
        if (type(simulation) is not SimulationSmart or simulation.autorisee is not True
                or not callable(simulation.executer_processus)):
            raise ValueError("Simulation SMART non autorisée.")
        budget = BudgetSmart(racine=budget)
    candidats = sorted(
        (bloc for bloc in observations if bloc.type_natif in {"disk", None}),
        key=lambda bloc: tuple(map(int, bloc.maj_min.split(":"))),
    )
    diagnostics = []
    eligibles, incertaine = _eligibles(candidats, blocs, simulation, budget, diagnostics)
    incertaine |= section["etat"] != "connu" or section["couverture"] != "complete"
    tentatives, exploitables, budget_epuise, empechee = (
        _lire_eligibles(eligibles, blocs, simulation, budget, diagnostics) if eligibles else (0, 0, False, False)
    )
    maximum = min(len(eligibles), collecte._MAX_DISQUES)
    motifs = set()
    if incertaine:
        motifs.add("eligibilite_indeterminee")
    if len(eligibles) > maximum:
        motifs.add("quota")
    if budget_epuise:
        if tentatives < maximum:
            motifs.add("budget")
        else:
            # La commande a été lancée. Le budget a empêché d'en retenir le résultat.
            diagnostics.append({"section": "blocs", "code": "smart_budget_collecte"})
    if empechee or tentatives > exploitables:
        motifs.add("collecte_empechee")
    couverture = "inconnue" if incertaine and not exploitables else "limitee" if motifs else "complete"
    return {
        "candidats": len(candidats), "eligibles": len(eligibles), "tentatives": tentatives,
        "observations_exploitables": exploitables, "couverture": couverture, "motifs": sorted(motifs),
    }, diagnostics
