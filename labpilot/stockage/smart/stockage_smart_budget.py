"""Contrôles coopératifs de l'échéance monotone de la famille SMART."""

from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from labpilot.stockage.stockage_budget import AcquisitionInterdite, BudgetStockage, _fin, _instant, _somme_inferieure
from labpilot.stockage.stockage_processus import _DELAI, _DELAI_NETTOYAGE


_DUREE_SMART = 4.0
_RESERVE_IDENTITE = 0.2
_IDENTITE_INITIALE = ContextVar("identite_initiale_smart", default=())


class ViolationFournisseurSmart(AcquisitionInterdite):
    """Interrompre la collecte sans exposer de contenu brut."""


@dataclass(frozen=True)
class LecturePassive:
    """Une acquisition unique. Même une erreur doit restituer les octets reçus."""

    octets: bytes
    etat: str  # complet, tronque, erreur ou absent (sans octets).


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

    @contextmanager
    def identite_initiale(self):
        """Applique les réserves aux consultations imbriquées sans recréer le budget."""
        jeton = _IDENTITE_INITIALE.set((*_IDENTITE_INITIALE.get(), self))
        try:
            yield
        finally:
            _IDENTITE_INITIALE.reset(jeton)

    def _verifier_temps(self, maintenant):
        if self.racine is not None:
            self.racine.verifier_integrite()
        if maintenant >= self.echeance:
            if self.racine is not None and self.racine.echeance <= self.echeance_locale:
                raise BudgetSmartEpuise("budget_global_temps_epuise")
            raise BudgetSmartEpuise()
        if any(budget is self for budget in _IDENTITE_INITIALE.get()):
            self._verifier_reserves(maintenant, identite_finale=True)

    def verifier(self):
        """Contrôle temporel seul, y compris après un débit exact."""
        self._verifier_temps(_instant(self.horloge()))

    def verifier_acquisition(self):
        maintenant = _instant(self.horloge())
        self._verifier_temps(maintenant)
        if self.racine is not None and not self.racine.octets_restants:
            raise BudgetSmartEpuise("budget_global_volume_epuise")
        return maintenant

    def violation(self, message, *, volume_inconnu=False):
        if self.racine is not None:
            self.racine.signaler_violation(volume_inconnu=volume_inconnu)
        raise ViolationFournisseurSmart(message) from None

    def lecture_bornee(self, fournisseur):
        if self.racine is not None:
            self.racine.verifier_integrite()
        try:
            lire = getattr(fournisseur, "acquerir_borne", None)
        except Exception:
            self.violation("Fournisseur inaccessible.", volume_inconnu=True)
        except BaseException:
            if self.racine is not None:
                self.racine.signaler_violation(volume_inconnu=True)
            raise
        if self.racine is None or not callable(lire):
            self.violation("Acquisition bornée indisponible.")
        return lire

    def acquerir(self, fournisseur, operation, chemin, maximum):
        """Le fournisseur borne avant lecture et ne débite jamais lui-même."""
        lire = self.lecture_bornee(fournisseur)
        self.verifier_acquisition()
        limite = self.racine.limite_lecture(maximum + 1)
        with consultation_bornee(self):
            try:
                resultat = lire(operation, chemin, limite=limite)
            except Exception:
                self.violation("Acquisition passive non documentée.", volume_inconnu=True)
            except BaseException:
                self.racine.signaler_violation(volume_inconnu=True)
                raise
            if type(resultat) is not LecturePassive or type(resultat.octets) is not bytes:
                self.violation("Résultat passif invalide.", volume_inconnu=True)
            taille = len(resultat.octets)
            if not self.racine.compteur_fiable:
                self.racine.verifier_integrite()
            if taille > self.racine.octets_restants:
                self.violation("Plafond global violé par le fournisseur.", volume_inconnu=True)
            self.racine.consommer(taille)
            self.racine.verifier_integrite()
            etat = resultat.etat
            if (taille > limite or type(etat) is not str or etat not in ("complet", "tronque", "erreur", "absent")
                    or (etat == "absent" and taille)):
                self.violation("Contrat de lecture passive violé.")
        if etat == "absent":
            raise FileNotFoundError
        if resultat.etat != "complet" or taille > maximum:
            if resultat.etat == "tronque" and not self.racine.octets_restants and taille <= maximum:
                raise BudgetSmartEpuise("budget_global_volume_epuise")
            raise OSError("Lecture passive inexploitable.")
        return resultat.octets

    def limite_travail(self, *, identite_finale=False):
        """Limite absolue avant nettoyage et éventuelle revérification."""
        reserve = _DELAI_NETTOYAGE + (_RESERVE_IDENTITE if identite_finale else 0.0)
        return _somme_inferieure(self.echeance, -reserve)

    def _verifier_reserves(self, maintenant, *, identite_finale):
        limite = self.limite_travail(identite_finale=identite_finale)
        if limite <= maintenant:
            if self.racine is not None and self.racine.echeance <= self.echeance_locale:
                if _somme_inferieure(self.echeance, -_DELAI_NETTOYAGE) <= maintenant:
                    raise BudgetSmartEpuise("reserve_nettoyage_insuffisante")
            raise BudgetSmartEpuise()
        return limite

    def echeance_commande(self, *, identite_finale=False):
        maintenant = self.verifier_acquisition()
        limite = self._verifier_reserves(maintenant, identite_finale=identite_finale)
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
