"""Orchestration interne de la collecte ATA."""

from dataclasses import dataclass
from time import monotonic

from labpilot.stockage import stockage_processus
from labpilot.stockage.linux.stockage_blocs import _nom
from labpilot.stockage.stockage_budget import AcquisitionInterdite
from .stockage_smart import IdentiteSmart, verifier_identite_smart
from .stockage_smart_budget import BudgetSmart, BudgetSmartEpuise, _DUREE_SMART, consultation_bornee
from .stockage_smart_hote import EtatHoteSmart, LireIndiceHote, evaluer_hote_smart
from .stockage_smart_rapport import CodeSmart, LectureSmart, interpreter_rapport, verifier_version


_FAMILLE = "smart"
_EXECUTABLES = tuple(f"{repertoire}/smartctl" for repertoire in stockage_processus._REPERTOIRES_SYSTEME)
_ARGUMENTS_VERSION = ("-j", "-V")
_ARGUMENTS_ATA = ("-j", "-q", "noserial", "-i", "-H", "-A", "-b", "exit", "-n", "standby,3,5", "-d", "ata")
_CODES_COMMUNS = {
    "budget_global_temps_epuise": CodeSmart.BUDGET_EPUISE,
    "budget_global_volume_epuise": CodeSmart.BUDGET_EPUISE,
    "reserve_nettoyage_insuffisante": CodeSmart.BUDGET_EPUISE,
    "processus_residuel": CodeSmart.PROCESSUS_RESIDUEL,
    "format_non_supporte": CodeSmart.VERSION_INCOMPATIBLE,
}
_MAX_DISQUES = 2


@dataclass(frozen=True)
class CollecteSmart:
    """Lectures dans l'ordre des identités sélectionnées et diagnostic global éventuel."""

    lectures: tuple[LectureSmart, ...] = ()
    ignores_quota: int = 0
    code: CodeSmart | None = None
    tentatives: int = 0
    causes: tuple[tuple[str | None, str], ...] = ()


def _code_processus(code):
    if code in _CODES_COMMUNS:
        return _CODES_COMMUNS[code]
    return CodeSmart(code)


def _verifier_executable(budget, executer_processus):
    with consultation_bornee(budget):
        if not stockage_processus._famille_disponible(_FAMILLE):
            return None, CodeSmart.PROCESSUS_RESIDUEL
    for executable in _EXECUTABLES:
        fin = budget.echeance_commande()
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


def _lire_disque(identite, acces_sysfs, executable, budget, executer_processus, au_lancement, noter):
    with budget.identite_initiale():
        with consultation_bornee(budget):
            if not stockage_processus._famille_disponible(_FAMILLE):
                return LectureSmart(CodeSmart.PROCESSUS_RESIDUEL)
        if not verifier_identite_smart(identite, acces=acces_sysfs, budget=budget):
            return LectureSmart(CodeSmart.IDENTITE_MODIFIEE)
    fin = budget.echeance_commande(identite_finale=True)
    arguments = (*_ARGUMENTS_ATA, f"/dev/{identite.bloc.kname}")
    lance = False
    initiale = code = identite_stable = None

    def lancement():
        nonlocal lance
        lance = True
        au_lancement()

    try:
        stdout, stderr, retour, code = executer_processus(
            _FAMILLE, (executable,), arguments, fin, au_lancement=lancement,
        )
    except BaseException as erreur:
        initiale = erreur
        raise
    finally:
        if lance and not isinstance(initiale, AcquisitionInterdite):
            try:
                budget.verifier_acquisition()
                with consultation_bornee(budget):
                    identite_stable = verifier_identite_smart(identite, acces=acces_sysfs, budget=budget)
            except BudgetSmartEpuise as erreur:
                noter(erreur.code)
            except BaseException as incident:
                if not isinstance(incident, Exception):
                    raise
                if isinstance(incident, AcquisitionInterdite) and isinstance(initiale, Exception):
                    noter(initiale.code if isinstance(initiale, BudgetSmartEpuise) else "echec_commande")
                    raise incident from initiale
                if initiale is not None and not isinstance(initiale, BudgetSmartEpuise):
                    raise initiale from incident
                raise
            finally:
                if not identite_stable and code in ("delai_depasse", "sortie_trop_grande", "echec_commande"):
                    noter(code)
    if not lance:
        return LectureSmart(_code_processus(code) if code else CodeSmart.ECHEC_COMMANDE)
    if identite_stable is None:
        return LectureSmart(CodeSmart.IDENTITE_FINALE_INCOMPLETE)
    if not identite_stable:
        return LectureSmart(CodeSmart.IDENTITE_MODIFIEE)
    if code:
        return LectureSmart(_code_processus(code))
    if stderr:
        return LectureSmart(CodeSmart.ECHEC_COMMANDE)
    with consultation_bornee(budget):
        return interpreter_rapport(stdout, retour, arguments)


def collecter_smart_ata(
    identites: tuple[IdentiteSmart, ...], *, acces_sysfs, lire_indice_hote: LireIndiceHote,
    attestation_physique: bool = False, echeance_globale: float | None = None,
    executer_processus=None, budget: BudgetSmart | None = None,
) -> CollecteSmart:
    """Collecte les deux premières identités internes déjà ordonnées par l'appelant.

    L'attestation provient du déploiement de confiance. Les deux accès sont
    injectés explicitement. Cette fonction n'est exposée à aucun outil public.
    L'échéance globale facultative est une échéance monotone de l'appelant.
    """
    if budget is None:
        fin = monotonic() + _DUREE_SMART
        budget = BudgetSmart(fin if echeance_globale is None else min(fin, echeance_globale), monotonic)
    elif echeance_globale is not None:
        raise ValueError("Échéances SMART concurrentes.")
    if budget.racine is not None and not callable(executer_processus):
        raise ValueError("Exécuteur SMART simulé obligatoire.")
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

    causes = []
    cible = None

    def noter(code):
        if budget.racine is not None and (cible, code) not in causes:
            causes.append((cible, code))

    def executer(*args, **options):
        if budget.racine is not None:
            budget.verifier_acquisition()
            options["budget"] = budget.racine
        sortie = executer_processus(*args, **options)
        if sortie[3] in _CODES_COMMUNS:
            noter(sortie[3])
        if budget.racine is not None:
            budget.racine.verifier_integrite()
        return sortie

    def interrompre(erreur):
        if isinstance(erreur, AcquisitionInterdite):
            noter("violation_fournisseur_smart")
            return CodeSmart.ECHEC_COMMANDE
        noter(erreur.code)
        return CodeSmart.BUDGET_EPUISE

    try:
        budget.echeance_commande()
    except (BudgetSmartEpuise, AcquisitionInterdite) as erreur:
        return CollecteSmart(ignores_quota=ignores, code=interrompre(erreur), causes=tuple(causes))

    verrou = stockage_processus._VERROU_SMART
    if not verrou.acquire(blocking=False):
        return CollecteSmart(ignores_quota=ignores, code=CodeSmart.COLLECTE_EN_COURS)
    try:
        with consultation_bornee(budget):
            hote = evaluer_hote_smart(lire_indice_hote, attestation_physique=attestation_physique, budget=budget)
        if hote != EtatHoteSmart.PHYSIQUE_ATTESTE:
            code = CodeSmart.HOTE_VIRTUALISE if hote == EtatHoteSmart.VIRTUALISE else CodeSmart.HOTE_INDETERMINE
            return CollecteSmart(ignores_quota=ignores, code=code)
        executable, erreur = _verifier_executable(budget, executer)
        if erreur:
            return CollecteSmart(ignores_quota=ignores, code=erreur, causes=tuple(causes))
        lectures = []
        tentatives = 0

        def noter_lancement():
            nonlocal tentatives
            tentatives += 1

        for identite in selection:
            cible = identite.bloc.maj_min
            try:
                lecture = _lire_disque(identite, acces_sysfs, executable, budget, executer, noter_lancement, noter)
            except (BudgetSmartEpuise, AcquisitionInterdite) as erreur:
                code = interrompre(erreur)
                lectures.extend([LectureSmart(code)] * (len(selection) - len(lectures)))
                break
            lectures.append(lecture)
            if lecture.code in {CodeSmart.IDENTITE_FINALE_INCOMPLETE, CodeSmart.BUDGET_EPUISE}:
                lectures.extend([LectureSmart(CodeSmart.BUDGET_EPUISE)] * (len(selection) - len(lectures)))
                break
        return CollecteSmart(tuple(lectures), ignores, tentatives=tentatives, causes=tuple(causes))
    except (BudgetSmartEpuise, AcquisitionInterdite) as erreur:
        return CollecteSmart(ignores_quota=ignores, code=interrompre(erreur), causes=tuple(causes))
    finally:
        verrou.release()
