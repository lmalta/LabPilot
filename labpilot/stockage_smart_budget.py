"""Contrôles coopératifs de l'échéance monotone de la famille SMART."""

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass


class BudgetSmartEpuise(Exception):
    """L'opération passive ne peut pas commencer ou finir dans le budget."""


@dataclass(frozen=True)
class BudgetSmart:
    echeance: float
    horloge: Callable[[], float]

    def verifier(self):
        if self.horloge() >= self.echeance:
            raise BudgetSmartEpuise()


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
