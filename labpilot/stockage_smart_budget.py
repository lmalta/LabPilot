"""Contrôles coopératifs de l'échéance monotone de la famille SMART."""

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass

from .stockage_budget import BudgetStockage, _fin, _instant, _somme_inferieure
from .stockage_processus import _DELAI, _DELAI_NETTOYAGE


_DUREE_SMART = 4.0
_RESERVE_IDENTITE = 0.2


class BudgetSmartEpuise(Exception):
    """L'opération passive ne peut pas commencer ou finir dans le budget."""

    def __init__(self, code="budget_epuise"):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, init=False)
class BudgetSmart:
    echeance_locale: float
    horloge: Callable[[], float]
    racine: BudgetStockage | None

    def __init__(self, echeance=None, horloge=None, *, racine: BudgetStockage | None = None):
        """Créer une seule fois à l'entrée SMART, ou reprendre l'échéance historique."""
        if racine is not None:
            if not isinstance(racine, BudgetStockage) or echeance is not None or horloge is not None:
                raise ValueError("La racine fournit seule l'horloge et borne la fenêtre SMART.")
            horloge = racine.horloge
            echeance = _fin(_instant(horloge()), _DUREE_SMART)
        if not callable(horloge):
            raise ValueError("Horloge SMART invalide.")
        object.__setattr__(self, "echeance_locale", _instant(echeance))
        object.__setattr__(self, "horloge", horloge)
        object.__setattr__(self, "racine", racine)

    @property
    def echeance(self):
        return self.echeance_locale if self.racine is None else min(self.echeance_locale, self.racine.echeance)

    def _verifier_temps(self, maintenant):
        if maintenant >= self.echeance:
            if self.racine is not None and self.racine.echeance <= self.echeance_locale:
                raise BudgetSmartEpuise("budget_global_temps_epuise")
            raise BudgetSmartEpuise()

    def verifier(self):
        """Contrôle temporel seul, y compris après un débit exact."""
        self._verifier_temps(_instant(self.horloge()))

    def verifier_acquisition(self):
        maintenant = _instant(self.horloge())
        self._verifier_temps(maintenant)
        if self.racine is not None and not self.racine.octets_restants:
            raise BudgetSmartEpuise("budget_global_volume_epuise")
        return maintenant

    def limite_travail(self, *, identite_finale=False):
        """Limite absolue avant nettoyage et éventuelle revérification."""
        reserve = _DELAI_NETTOYAGE + (_RESERVE_IDENTITE if identite_finale else 0.0)
        return _somme_inferieure(self.echeance, -reserve)

    def echeance_commande(self, *, identite_finale=False):
        maintenant = self.verifier_acquisition()
        limite = self.limite_travail(identite_finale=identite_finale)
        if limite <= maintenant:
            if self.racine is not None and self.racine.echeance <= self.echeance_locale:
                if _somme_inferieure(self.echeance, -_DELAI_NETTOYAGE) <= maintenant:
                    raise BudgetSmartEpuise("reserve_nettoyage_insuffisante")
            raise BudgetSmartEpuise()
        return min(_fin(maintenant, _DELAI), limite)


@contextmanager
def consultation_bornee(budget: BudgetSmart | None):
    """Vérifie aux frontières d'une opération synchrone, sans l'interrompre."""
    if budget is not None:
        budget.verifier()
    try:
        yield
    except OSError:
        if budget is not None:
            budget.verifier()
        raise
    else:
        if budget is not None:
            budget.verifier()
