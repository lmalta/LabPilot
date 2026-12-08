"""Orchestration interne de la collecte ATA."""

from dataclasses import dataclass
from time import monotonic

from . import stockage_processus
from .stockage_blocs import _nom
from .stockage_smart import IdentiteSmart, verifier_identite_smart
from .stockage_smart_budget import BudgetSmart, BudgetSmartEpuise, consultation_bornee
from .stockage_smart_hote import EtatHoteSmart, LireIndiceHote, evaluer_hote_smart
from .stockage_smart_rapport import CodeSmart, LectureSmart, interpreter_rapport, verifier_version


_FAMILLE = "smart"
_EXECUTABLES = tuple(f"{repertoire}/smartctl" for repertoire in stockage_processus._REPERTOIRES_SYSTEME)
_ARGUMENTS_VERSION = ("-j", "-V")
_ARGUMENTS_ATA = ("-j", "-q", "noserial", "-i", "-H", "-A", "-b", "exit", "-n", "standby,3,5", "-d", "ata")
_BUDGET = 4.0
# Fenêtre de travail pour la revérification, distincte du nettoyage du processus.
_RESERVE_IDENTITE_FINALE = 0.2
_MAX_DISQUES = 2


@dataclass(frozen=True)
class CollecteSmart:
    """Lectures dans l'ordre des identités sélectionnées et diagnostic global éventuel."""

    lectures: tuple[LectureSmart, ...] = ()
    ignores_quota: int = 0
    code: CodeSmart | None = None
    tentatives: int = 0


def _echeance_commande(echeance, *, reserve=0.0):
    maintenant = monotonic()
    fin = min(maintenant + stockage_processus._DELAI, echeance - stockage_processus._DELAI_NETTOYAGE - reserve)
    return fin if maintenant < fin else None


def _code_processus(code):
    if code == "format_non_supporte":
        return CodeSmart.VERSION_INCOMPATIBLE
    return CodeSmart(code)


def _verifier_executable(budget, executer_processus):
    with consultation_bornee(budget):
        if not stockage_processus._famille_disponible(_FAMILLE):
            return None, CodeSmart.PROCESSUS_RESIDUEL
    for executable in _EXECUTABLES:
        fin = _echeance_commande(budget.echeance)
        if fin is None:
            return None, CodeSmart.BUDGET_EPUISE
        stdout, stderr, retour, code = executer_processus(
            _FAMILLE, (executable,), _ARGUMENTS_VERSION, fin,
        )
        if code == "outil_absent":
            # Recherche dans les chemins de confiance, avant qu'un processus soit lancé.
            continue
        if code:
            return None, _code_processus(code)
        with consultation_bornee(budget):
            if stderr:
                return None, CodeSmart.ECHEC_COMMANDE
            erreur = verifier_version(stdout, retour, _ARGUMENTS_VERSION)
        return (None, erreur) if erreur else (executable, None)
    return None, CodeSmart.OUTIL_ABSENT


def _lire_disque(identite, acces_sysfs, executable, budget, executer_processus, au_lancement):
    limite_initiale = budget.echeance - stockage_processus._DELAI_NETTOYAGE - _RESERVE_IDENTITE_FINALE
    initial = BudgetSmart(limite_initiale, budget.horloge)
    try:
        with consultation_bornee(initial):
            if not stockage_processus._famille_disponible(_FAMILLE):
                return LectureSmart(CodeSmart.PROCESSUS_RESIDUEL)
        if not verifier_identite_smart(identite, acces=acces_sysfs, budget=initial):
            return LectureSmart(CodeSmart.IDENTITE_MODIFIEE)
    except BudgetSmartEpuise:
        return LectureSmart(CodeSmart.BUDGET_EPUISE)
    fin = _echeance_commande(budget.echeance, reserve=_RESERVE_IDENTITE_FINALE)
    if fin is None:
        return LectureSmart(CodeSmart.BUDGET_EPUISE)

    arguments = (*_ARGUMENTS_ATA, f"/dev/{identite.bloc.kname}")
    try:
        stdout, stderr, retour, code = executer_processus(
            _FAMILLE, (executable,), arguments, fin, au_lancement=au_lancement,
        )
    finally:
        try:
            with consultation_bornee(budget):
                identite_stable = verifier_identite_smart(identite, acces=acces_sysfs, budget=budget)
        except BudgetSmartEpuise:
            identite_stable = None

    if identite_stable is None:
        return LectureSmart(CodeSmart.IDENTITE_FINALE_INCOMPLETE)
    if not identite_stable:
        return LectureSmart(CodeSmart.IDENTITE_MODIFIEE)
    if code:
        return LectureSmart(_code_processus(code))
    if stderr:
        return LectureSmart(CodeSmart.ECHEC_COMMANDE)
    try:
        with consultation_bornee(budget):
            return interpreter_rapport(stdout, retour, arguments)
    except BudgetSmartEpuise:
        return LectureSmart(CodeSmart.BUDGET_EPUISE)


def collecter_smart_ata(
    identites: tuple[IdentiteSmart, ...], *, acces_sysfs, lire_indice_hote: LireIndiceHote,
    attestation_physique: bool = False, echeance_globale: float | None = None,
    executer_processus=None,
) -> CollecteSmart:
    """Collecte les deux premières identités internes déjà ordonnées par l'appelant.

    L'attestation provient du déploiement de confiance. Les deux accès sont
    injectés explicitement. Cette fonction n'est exposée à aucun outil public.
    L'échéance globale facultative est une échéance monotone de l'appelant.
    """
    debut = monotonic()
    if executer_processus is None:
        executer_processus = stockage_processus._executer_processus
    selection = identites[:_MAX_DISQUES]
    ignores = len(identites) - len(selection)
    if not selection:
        return CollecteSmart()
    if any(type(identite) is not IdentiteSmart or _nom(identite.bloc.kname) is None for identite in selection):
        return CollecteSmart(ignores_quota=ignores, code=CodeSmart.IDENTITE_INVALIDE)
    if len({identite.bloc.maj_min for identite in selection}) != len(selection) or len({
        identite.bloc.kname for identite in selection
    }) != len(selection):
        return CollecteSmart(ignores_quota=ignores, code=CodeSmart.IDENTITE_INVALIDE)

    echeance = debut + _BUDGET
    if echeance_globale is not None:
        echeance = min(echeance, echeance_globale)
    if _echeance_commande(echeance) is None:
        return CollecteSmart(ignores_quota=ignores, code=CodeSmart.BUDGET_EPUISE)

    verrou = stockage_processus._VERROU_SMART
    if not verrou.acquire(blocking=False):
        return CollecteSmart(ignores_quota=ignores, code=CodeSmart.COLLECTE_EN_COURS)
    try:
        budget = BudgetSmart(echeance, monotonic)
        with consultation_bornee(budget):
            hote = evaluer_hote_smart(lire_indice_hote, attestation_physique=attestation_physique, budget=budget)
        if hote != EtatHoteSmart.PHYSIQUE_ATTESTE:
            code = CodeSmart.HOTE_VIRTUALISE if hote == EtatHoteSmart.VIRTUALISE else CodeSmart.HOTE_INDETERMINE
            return CollecteSmart(ignores_quota=ignores, code=code)
        executable, erreur = _verifier_executable(budget, executer_processus)
        if erreur:
            return CollecteSmart(ignores_quota=ignores, code=erreur)
        lectures = []
        tentatives = 0

        def noter_lancement():
            nonlocal tentatives
            tentatives += 1

        for identite in selection:
            lecture = _lire_disque(identite, acces_sysfs, executable, budget, executer_processus, noter_lancement)
            lectures.append(lecture)
            if lecture.code in {CodeSmart.IDENTITE_FINALE_INCOMPLETE, CodeSmart.BUDGET_EPUISE}:
                lectures.extend([LectureSmart(CodeSmart.BUDGET_EPUISE)] * (len(selection) - len(lectures)))
                break
        return CollecteSmart(tuple(lectures), ignores, tentatives=tentatives)
    except BudgetSmartEpuise:
        return CollecteSmart(ignores_quota=ignores, code=CodeSmart.BUDGET_EPUISE)
    finally:
        verrou.release()
