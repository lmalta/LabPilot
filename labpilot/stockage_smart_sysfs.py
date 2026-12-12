"""Accès passif borné à la topologie SMART dans une vue Linux de confiance."""

import os
import re
import stat
from contextlib import contextmanager

from .stockage_smart_budget import BudgetSmart, consultation_bornee


_PROFONDEUR = 24
_LONGUEUR_CHEMIN = 1024
_MAX_OPERATIONS = 128
_MAX_LECTURE = 32
_COMPOSANT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:+!\-]{0,127}")
_ATTRIBUTS_PASSIFS = frozenset({"dev", "diskseq", "nr_pmp_links", "class", "target_port_protocols"})
_DRAPEAUX_DOSSIER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


class TopologieInvalide(OSError):
    """La consultation ne permet pas de confirmer la topologie attendue."""


def _verifier_chemin(chemin):
    if not 1 <= len(chemin) <= _PROFONDEUR or any(not _COMPOSANT.fullmatch(nom) for nom in chemin):
        raise TopologieInvalide()
    if sum(len(nom) + 1 for nom in chemin) > _LONGUEUR_CHEMIN:
        raise TopologieInvalide()


@contextmanager
def _ouvrir(chemin, drapeaux, budget, **options):
    if budget is not None:
        budget.verifier()
    fd = os.open(chemin, drapeaux, **options)
    try:
        if budget is not None:
            budget.verifier()
        yield fd
    finally:
        # Même à échéance épuisée, libérer tout descripteur déjà acquis.
        os.close(fd)


@contextmanager
def _dossier(chemin, budget):
    """Ouvre uniquement des répertoires sur le chemin, sans suivre leurs liens."""
    if budget is not None:
        budget.verifier()
    descripteur = os.open("/sys", _DRAPEAUX_DOSSIER)
    try:
        if budget is not None:
            budget.verifier()
        for composant in chemin:
            if budget is not None:
                budget.verifier()
            suivant = os.open(composant, _DRAPEAUX_DOSSIER, dir_fd=descripteur)
            precedent, descripteur = descripteur, suivant
            os.close(precedent)
            if budget is not None:
                budget.verifier()
        yield descripteur
    finally:
        os.close(descripteur)


class AccesSysfs:
    """Primitives Linux injectables, sans ouverture des nœuds de /dev."""

    def __init__(self, budget: BudgetSmart | None = None):
        if budget is not None and budget.racine is not None:
            budget.violation("Accès sysfs réel non qualifié.")
        self._budget = budget

    def _appeler(self, operation, *arguments, **options):
        with consultation_bornee(self._budget):
            return operation(*arguments, **options)

    def lstat(self, chemin):
        _verifier_chemin(chemin)
        with _dossier(chemin[:-1], self._budget) as parent:
            return self._appeler(os.stat, chemin[-1], dir_fd=parent, follow_symlinks=False)

    def readlink(self, chemin):
        _verifier_chemin(chemin)
        with _dossier(chemin[:-1], self._budget) as parent:
            return self._appeler(os.readlink, chemin[-1], dir_fd=parent)

    def lire(self, chemin):
        _verifier_chemin(chemin)
        if chemin[-1] not in _ATTRIBUTS_PASSIFS:
            raise TopologieInvalide()
        with _dossier(chemin[:-1], self._budget) as parent:
            infos = self._appeler(os.stat, chemin[-1], dir_fd=parent, follow_symlinks=False)
            if not stat.S_ISREG(infos.st_mode):
                raise TopologieInvalide()
            drapeaux = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            with _ouvrir(chemin[-1], drapeaux, self._budget, dir_fd=parent) as fd:
                if not stat.S_ISREG(self._appeler(os.fstat, fd).st_mode):
                    raise TopologieInvalide()
                valeur = bytearray()
                while morceau := self._appeler(os.read, fd, _MAX_LECTURE + 1 - len(valeur)):
                    valeur.extend(morceau)
                    if len(valeur) > _MAX_LECTURE:
                        raise TopologieInvalide()
                return bytes(valeur)

    def non_vide(self, chemin):
        _verifier_chemin(chemin)
        if chemin[-1] != "holders":
            raise TopologieInvalide()
        with _dossier(chemin, self._budget) as fd:
            if self._budget is not None:
                self._budget.verifier()
            with os.scandir(fd) as entrees:
                return self._appeler(next, entrees, None) is not None

    def noeud_bloc(self, kname):
        _verifier_chemin((kname,))
        with _ouvrir("/dev", _DRAPEAUX_DOSSIER, self._budget) as racine:
            return self._appeler(os.stat, kname, dir_fd=racine, follow_symlinks=False)


def _cible_lien(parent, cible):
    if type(cible) is not str or not 1 <= len(cible) <= _LONGUEUR_CHEMIN:
        raise TopologieInvalide()
    if cible.startswith("/"):
        if not cible.startswith("/sys/"):
            raise TopologieInvalide()
        composants = cible[5:].split("/")
        resultat = []
    else:
        composants = cible.split("/")
        resultat = list(parent)
    if len(composants) > 2 * _PROFONDEUR:
        raise TopologieInvalide()
    prefixe_relatif = not cible.startswith("/")
    for nom in composants:
        if nom == ".." and prefixe_relatif and resultat:
            resultat.pop()
        elif _COMPOSANT.fullmatch(nom):
            prefixe_relatif = False
            resultat.append(nom)
        else:
            raise TopologieInvalide()
        if len(resultat) > _PROFONDEUR:
            raise TopologieInvalide()
    chemin = tuple(resultat)
    _verifier_chemin(chemin)
    return chemin


class Consultation:
    """Un budget d'opérations par disque, partagé par les recoupements."""

    def __init__(self, acces, budget: BudgetSmart | None = None):
        if budget is not None and budget.racine is not None:
            if isinstance(acces, AccesSysfs):
                budget.violation("Accès sysfs réel non qualifié.")
            budget.lecture_bornee(acces)
        self._acces = AccesSysfs(budget) if budget is not None and type(acces) is AccesSysfs else acces
        self._budget = budget
        self._restant = _MAX_OPERATIONS

    def _appeler(self, operation, argument, maximum=None):
        if self._restant == 0:
            raise TopologieInvalide()
        self._restant -= 1
        if self._budget is not None and self._budget.racine is not None:
            if maximum is not None:
                return self._budget.acquerir(self._acces, operation, argument, maximum)
            self._budget.verifier_acquisition()
        with consultation_bornee(self._budget):
            try:
                methode = getattr(self._acces, operation)
                if self._budget is not None and self._budget.racine is not None:
                    self._budget.racine.verifier_integrite()
                return methode(argument)
            except OSError:
                raise  # Métadonnées structurées sans acquisition de contenu.
            except Exception:
                if self._budget is not None and self._budget.racine is not None:
                    self._budget.violation("Fournisseur de métadonnées invalide.")
                raise
            except BaseException:
                if self._budget is not None and self._budget.racine is not None:
                    self._budget.racine.signaler_violation(volume_inconnu=False)
                raise

    def lien(self, chemin, *, racines, facultatif=False):
        _verifier_chemin(chemin)
        try:
            brut = self._appeler("readlink", chemin, _LONGUEUR_CHEMIN)
            if self._budget is not None and self._budget.racine is not None:
                try:
                    brut = brut.decode("ascii")
                except UnicodeDecodeError:
                    raise TopologieInvalide() from None
        except FileNotFoundError:
            if facultatif:
                return None
            raise
        cible = _cible_lien(chemin[:-1], brut)
        if cible[0] not in racines or not stat.S_ISDIR(self._appeler("lstat", cible).st_mode):
            # La cible doit être un répertoire canonique. Aucun enchaînement de liens.
            raise TopologieInvalide()
        return cible

    def existe(self, chemin):
        _verifier_chemin(chemin)
        try:
            self._appeler("lstat", chemin)
        except FileNotFoundError:
            return False
        return True

    def lire(self, chemin):
        _verifier_chemin(chemin)
        if chemin[-1] not in _ATTRIBUTS_PASSIFS:
            raise TopologieInvalide()
        valeur = self._appeler("lire", chemin, _MAX_LECTURE)
        if type(valeur) is not bytes or len(valeur) > _MAX_LECTURE:
            raise TopologieInvalide()
        return valeur

    def a_des_dependants(self, chemin):
        chemin = (*chemin, "holders")
        _verifier_chemin(chemin)
        # Le fournisseur borné retourne les octets de la première entrée ou une fin établie.
        return bool(self._appeler("non_vide", chemin, _LONGUEUR_CHEMIN))

    def noeud_bloc(self, kname):
        _verifier_chemin((kname,))
        return self._appeler("noeud_bloc", kname)
