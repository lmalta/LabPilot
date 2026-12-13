"""Budget coopératif d'une collecte séquentielle du stockage Linux.

Vérifier l'admission, dimensionner la lecture, puis acquérir les données.
Débiter immédiatement les octets reçus, contrôler de nouveau l'échéance
avec temps_restant(), puis valider ou rejeter les données.
"""

from collections.abc import Callable
from copy import copy
from dataclasses import dataclass, field
from math import fsum, inf, isfinite, nextafter
from time import monotonic


_CAPACITE = 8 * 1024 * 1024


class AcquisitionInterdite(RuntimeError):
    """Violation terminale pour toute la collecte."""


class TempsEpuise(Exception):
    """L'échéance de travail est atteinte."""


class VolumeEpuise(Exception):
    """La capacité restante ne permet pas l'acquisition."""


class ReserveInsuffisante(Exception):
    """Il ne reste aucune fenêtre de travail après déduction de la réserve."""


def _instant(valeur):
    if type(valeur) not in (int, float):
        raise ValueError("Instant ou durée non numérique.")
    try:
        valeur = float(valeur)
    except OverflowError as erreur:
        raise ValueError("Instant ou durée hors limites.") from erreur
    if not isfinite(valeur):
        raise ValueError("Instant ou durée non fini.")
    return valeur


def _duree(valeur):
    valeur = _instant(valeur)
    if valeur < 0:
        raise ValueError("Durée négative.")
    return valeur


def _somme_inferieure(a, b):
    """Corrige uniquement les arrondis vers le haut, y compris pour b négatif."""
    somme = _instant(a + b)
    if fsum((a, b, -somme)) < 0:
        return _instant(nextafter(somme, -inf))
    return somme


def _fin(debut, duree):
    fin = _somme_inferieure(debut, duree)
    if duree > 0 and fin <= debut:
        raise ValueError("Durée positive non représentable.")
    return fin


def _octets(nombre):
    if type(nombre) is not int or nombre < 0:
        raise ValueError("Nombre d'octets invalide.")
    return nombre


@dataclass(frozen=True, eq=False)
class _Compteur:
    capacite: int
    consommes: int = field(default=0, init=False)
    interdit: bool = field(default=False, init=False)
    fiable: bool = field(default=True, init=False)

    def debiter(self, nombre):
        total = self.consommes + _octets(nombre)
        if total > self.capacite:
            raise VolumeEpuise()
        object.__setattr__(self, "consommes", total)


@dataclass(frozen=True, init=False, eq=False)
class BudgetStockage:
    """Une échéance absolue et un compteur commun à toutes ses échéances secondaires."""

    echeance: float
    horloge: Callable[[], float]
    _compteur: _Compteur = field(repr=False)

    def __init__(self, echeance, capacite=_CAPACITE, horloge=monotonic):
        if not callable(horloge):
            raise ValueError("Horloge invalide.")
        object.__setattr__(self, "echeance", _instant(echeance))
        object.__setattr__(self, "horloge", horloge)
        object.__setattr__(self, "_compteur", _Compteur(_octets(capacite)))

    @classmethod
    def creer(cls, duree=18.0, *, capacite=_CAPACITE, horloge=monotonic):
        """Démarre une collecte indépendante avec une horloge monotone."""
        if not callable(horloge):
            raise ValueError("Horloge invalide.")
        return cls(_fin(_instant(horloge()), _duree(duree)), capacite, horloge)

    def temps_restant(self) -> float:
        return max(0.0, _somme_inferieure(self.echeance, -_instant(self.horloge())))

    def secondaire(self, duree):
        """Réduit la fenêtre de travail en conservant le même compteur par référence."""
        fin = _fin(_instant(self.horloge()), _duree(duree))
        vue = copy(self)
        object.__setattr__(vue, "echeance", min(self.echeance, fin))
        return vue

    def signaler_violation(self, *, volume_inconnu: bool) -> None:
        """Toutes les vues partagent l'arrêt et une éventuelle perte de fiabilité."""
        object.__setattr__(self._compteur, "interdit", True)
        if volume_inconnu:
            object.__setattr__(self._compteur, "fiable", False)

    @property
    def compteur_fiable(self) -> bool:
        return self._compteur.fiable

    def verifier_integrite(self) -> None:
        if self._compteur.interdit:
            raise AcquisitionInterdite("Acquisitions définitivement interdites.")

    def verifier(self) -> None:
        """Autorise une nouvelle acquisition si le temps puis le volume le permettent."""
        self._verifier_acquisition(_instant(self.horloge()))

    def _verifier_acquisition(self, maintenant):
        self.verifier_integrite()
        if maintenant >= self.echeance:
            raise TempsEpuise()
        if self.octets_restants == 0:
            raise VolumeEpuise()

    def echeance_unitaire(self, delai, *, reserve=0.0) -> float:
        """Vérifie l'admission et borne le travail en préservant la réserve totale."""
        delai = _duree(delai)
        reserve = _duree(reserve)
        if delai == 0:
            raise ValueError("Délai unitaire nul.")
        maintenant = _instant(self.horloge())
        self._verifier_acquisition(maintenant)
        limite = _somme_inferieure(self.echeance, -reserve)
        if limite <= maintenant:
            raise ReserveInsuffisante()
        return min(_fin(maintenant, delai), limite)

    @property
    def capacite(self) -> int:
        return self._compteur.capacite

    @property
    def octets_consommes(self) -> int:
        if not self.compteur_fiable:
            raise AcquisitionInterdite("Volume acquis inconnu.")
        return self._compteur.consommes

    @property
    def octets_restants(self) -> int:
        return self.capacite - self.octets_consommes

    def limite_lecture(self, taille) -> int:
        """Dimensionne sans autorisation temporelle ni débit. Zéro interdit la lecture."""
        self.verifier_integrite()
        return min(_octets(taille), self.octets_restants)

    def consommer(self, nombre) -> None:
        """Débite les octets déjà acquis, même après expiration ou rejet des données."""
        self._compteur.debiter(nombre)
