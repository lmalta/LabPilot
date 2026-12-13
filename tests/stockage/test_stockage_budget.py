"""Contrôles du budget commun sans attente ni acquisition réelle."""

from dataclasses import FrozenInstanceError, replace
from fractions import Fraction
from math import inf, nextafter
from sys import float_info

import pytest

from labpilot.stockage.stockage_budget import AcquisitionInterdite, BudgetStockage, ReserveInsuffisante, TempsEpuise, VolumeEpuise


class Horloge:
    instant = 100.0

    def __call__(self):
        return self.instant


@pytest.fixture
def horloge():
    return Horloge()


@pytest.fixture
def budget(horloge):
    return BudgetStockage.creer(horloge=horloge)


def test_limites_initiales_et_echeance_absolue(budget, horloge):
    assert budget.echeance == 118
    assert budget.temps_restant() == 18
    assert budget.capacite == budget.octets_restants == 8_388_608
    assert budget.octets_consommes == 0
    horloge.instant += 7
    budget.verifier()
    assert budget.temps_restant() == budget.temps_restant() == 11
    assert budget.echeance == 118


@pytest.mark.parametrize("champ", ["echeance", "capacite", "horloge", "octets_consommes"])
def test_limites_protegees(budget, champ):
    with pytest.raises(FrozenInstanceError):
        setattr(budget, champ, 0)


@pytest.mark.parametrize("instant", [118, 119])
def test_expiration(budget, horloge, instant):
    horloge.instant = instant
    assert budget.temps_restant() == 0
    with pytest.raises(TempsEpuise):
        budget.verifier()
    with pytest.raises(TempsEpuise):
        budget.echeance_unitaire(2)
    assert budget.secondaire(3).echeance == 118


def test_reduction_et_imbrication(budget, horloge):
    famille = budget.secondaire(3)
    assert famille.echeance == 103
    assert famille.echeance_unitaire(0.5, reserve=0.2) == 100.5
    horloge.instant += 2
    assert famille.secondaire(4).echeance == 103
    assert famille.echeance_unitaire(2, reserve=0.2) == pytest.approx(102.8)
    assert famille.secondaire(0.5).echeance == 102.5
    assert budget.secondaire(30).echeance == budget.echeance == 118


def test_reserves_cumulees(budget, horloge):
    famille = budget.secondaire(4)
    horloge.instant = 103
    assert famille.echeance_unitaire(2, reserve=0.2 + 0.2) == pytest.approx(103.6)
    assert famille.echeance == 104


@pytest.mark.parametrize("reste", [0.1, 0.2])
def test_reserve_sans_fenetre_de_travail(horloge, reste):
    budget = BudgetStockage.creer(reste, horloge=horloge)
    with pytest.raises(ReserveInsuffisante):
        budget.echeance_unitaire(2, reserve=0.2)
    budget.verifier()


_INVALIDES = [True, False, None, "1", -1, float("nan"), float("inf"), -float("inf")]


@pytest.mark.parametrize("valeur", [*_INVALIDES, 10**400])
def test_durees_et_reserves_invalides(budget, horloge, valeur):
    for operation in (
        lambda: BudgetStockage.creer(valeur, horloge=horloge),
        lambda: budget.secondaire(valeur),
        lambda: budget.echeance_unitaire(valeur),
        lambda: budget.echeance_unitaire(1, reserve=valeur),
    ):
        with pytest.raises(ValueError):
            operation()
    assert budget.octets_consommes == 0


def test_duree_nulle_et_delai_nul(budget, horloge):
    assert BudgetStockage.creer(0, horloge=horloge).temps_restant() == 0
    assert budget.secondaire(0).temps_restant() == 0
    with pytest.raises(ValueError):
        budget.echeance_unitaire(0)


@pytest.mark.parametrize("valeur", [True, None, "0", float("nan"), float("inf"), -float("inf")])
def test_horloge_invalide(budget, horloge, valeur):
    horloge.instant = valeur
    with pytest.raises(ValueError):
        BudgetStockage.creer(horloge=horloge)
    with pytest.raises(ValueError):
        budget.verifier()
    with pytest.raises(ValueError):
        BudgetStockage.creer(horloge=valeur)


def test_calculs_non_finis(horloge):
    maximum = float_info.max
    horloge.instant = maximum
    with pytest.raises(ValueError):
        BudgetStockage.creer(maximum, horloge=horloge)
    budget = BudgetStockage.creer(0, horloge=horloge)
    horloge.instant = maximum / 2
    with pytest.raises(ValueError):
        budget.secondaire(maximum)
    with pytest.raises(ValueError):
        budget.echeance_unitaire(maximum)
    horloge.instant = -maximum
    with pytest.raises(ValueError):
        budget.temps_restant()


def test_lecture_partielle_et_rejet_sans_remboursement(horloge):
    budget = BudgetStockage.creer(capacite=10, horloge=horloge)
    assert budget.limite_lecture(6) == 6
    assert budget.octets_consommes == 0
    budget.consommer(4)
    assert budget.limite_lecture(65536) == 6
    budget.consommer(3)
    budget.consommer(0)
    assert budget.octets_consommes == 7
    assert budget.octets_restants == 3
    budget.consommer(3)
    assert budget.octets_restants == budget.limite_lecture(1) == 0
    with pytest.raises(VolumeEpuise):
        budget.verifier()
    with pytest.raises(VolumeEpuise):
        budget.echeance_unitaire(2)
    with pytest.raises(VolumeEpuise):
        budget.consommer(1)
    assert budget.octets_consommes == 10


@pytest.mark.parametrize("nombre", [6, 1000])
def test_depassement_sans_debit(horloge, nombre):
    budget = BudgetStockage.creer(capacite=7, horloge=horloge)
    budget.consommer(2)
    with pytest.raises(VolumeEpuise):
        budget.consommer(nombre)
    assert (budget.octets_consommes, budget.octets_restants) == (2, 5)


@pytest.mark.parametrize("valeur", [*_INVALIDES, 1.0, 0.5])
def test_octets_invalides_sans_mutation(budget, horloge, valeur):
    budget.consommer(7)
    with pytest.raises(ValueError):
        BudgetStockage.creer(capacite=valeur, horloge=horloge)
    with pytest.raises(ValueError):
        budget.limite_lecture(valeur)
    with pytest.raises(ValueError):
        budget.consommer(valeur)
    assert budget.octets_consommes == 7


def test_partage_et_isolation(budget, horloge):
    autre = BudgetStockage.creer(horloge=horloge)
    budget.consommer(1)
    premier = budget.secondaire(4)
    premier.consommer(2)
    second = budget.secondaire(3)
    imbrique = premier.secondaire(1)
    assert imbrique.octets_consommes == second.octets_consommes == 3
    imbrique.consommer(4)
    budget.consommer(8)
    for vue in (budget, premier, second, imbrique):
        assert vue.octets_consommes == 15
        assert vue.octets_restants == 8_388_608 - 15
    autre.consommer(5)
    assert autre.octets_consommes == 5
    assert budget.octets_consommes == 15


def test_debit_apres_expiration_et_priorite_temporelle(budget, horloge):
    taille = budget.limite_lecture(budget.capacite)
    horloge.instant = budget.echeance
    budget.consommer(taille)
    assert budget.octets_restants == 0
    with pytest.raises(TempsEpuise):
        budget.verifier()
    with pytest.raises(TempsEpuise):
        budget.echeance_unitaire(2, reserve=1)


def test_volume_prioritaire_sur_reserve_insuffisante(horloge):
    budget = BudgetStockage.creer(1, capacite=0, horloge=horloge)
    with pytest.raises(VolumeEpuise):
        budget.echeance_unitaire(1, reserve=1)
    with pytest.raises(ValueError):
        budget.echeance_unitaire(1, reserve=True)


def test_delai_trop_petit_pour_l_horloge(budget):
    with pytest.raises(ValueError):
        budget.echeance_unitaire(float_info.min)


def test_constructeur_sans_injection(horloge):
    budget = BudgetStockage(118, 10, horloge)
    assert budget.octets_consommes == 0
    with pytest.raises(TypeError):
        BudgetStockage(118, 10, horloge, None)
    with pytest.raises(TypeError):
        BudgetStockage(118, _compteur=budget._compteur)
    with pytest.raises(TypeError):
        BudgetStockage(118, consommes=-1)
    with pytest.raises(TypeError):
        type(budget._compteur)(10, consommes=-1)
    assert budget.octets_restants == 10


def test_capacite_unique_et_debit_preserve(horloge):
    parent = BudgetStockage.creer(capacite=9, horloge=horloge)
    parent.consommer(4)
    enfant = parent.secondaire(3).secondaire(2)
    assert enfant._compteur is parent._compteur
    with pytest.raises(FrozenInstanceError):
        enfant._compteur.capacite = 20
    with pytest.raises(FrozenInstanceError):
        enfant._compteur.consommes = 0
    with pytest.raises(TypeError):
        replace(enfant, capacite=20)
    with pytest.raises(VolumeEpuise):
        enfant.consommer(6)
    assert parent.capacite == enfant.capacite == 9
    assert parent.octets_restants == enfant.octets_restants == 5
    enfant.consommer(5)
    assert parent.octets_restants == 0
    assert BudgetStockage(118, 9, horloge).octets_restants == 9


@pytest.mark.parametrize("origine", [-100.1, 0.0, 0.1, 1.1, 100.0, 1e9])
@pytest.mark.parametrize("reserve", [0.2, 0.2 + 0.2, 0.1 + 0.2])
def test_reserve_exacte_ou_superieure_sans_fenetre(horloge, origine, reserve):
    horloge.instant = origine
    budget = BudgetStockage.creer(reserve, horloge=horloge)
    autre = BudgetStockage.creer(4, horloge=horloge).secondaire(2).secondaire(reserve)
    for vue in (budget, autre):
        assert vue.temps_restant() <= reserve
        for minimum in (reserve, nextafter(reserve, inf)):
            with pytest.raises(ReserveInsuffisante):
                vue.echeance_unitaire(1, reserve=minimum)


@pytest.mark.parametrize("origine", [-1.1, 0.1, 100.1, 1e9])
def test_bornes_flottantes_comparees_aux_valeurs_exactes(horloge, origine):
    horloge.instant = origine
    budget = BudgetStockage.creer(0.7, horloge=horloge).secondaire(0.6)
    assert Fraction(budget.echeance) <= Fraction(origine) + Fraction(0.6)
    horloge.instant += 0.1
    fin = budget.echeance_unitaire(1, reserve=0.2)
    assert fin > horloge.instant
    assert Fraction(fin) + Fraction(0.2) <= Fraction(budget.echeance)
    courte = budget.echeance_unitaire(0.1)
    assert horloge.instant < courte < fin
    assert Fraction(courte) <= Fraction(horloge.instant) + Fraction(0.1)


def test_duree_positive_non_representable_partout(horloge, budget):
    for duree in (float_info.min, 0.75 * (nextafter(100.0, inf) - 100.0)):
        with pytest.raises(ValueError):
            BudgetStockage.creer(duree, horloge=horloge)
        with pytest.raises(ValueError):
            budget.secondaire(duree)
        with pytest.raises(ValueError):
            budget.echeance_unitaire(duree)


def test_plus_petite_fenetre_representable(horloge):
    horloge.instant = 1.0
    pas = nextafter(1.0, inf) - 1.0
    budget = BudgetStockage.creer(2 * pas, horloge=horloge)
    assert budget.echeance_unitaire(pas, reserve=pas) == nextafter(1.0, inf)


def test_dimensionnement_ne_vaut_pas_admission(horloge, budget):
    budget.verifier()
    taille = budget.limite_lecture(5)
    horloge.instant = budget.echeance
    budget.consommer(taille)
    assert budget.temps_restant() == 0
    assert budget.octets_consommes == 5
    assert budget.limite_lecture(4) == 4
    with pytest.raises(TempsEpuise):
        budget.verifier()


def test_violation_irreversible_partagee(horloge):
    racine = BudgetStockage.creer(horloge=horloge)
    racine.consommer(7)
    vue = racine.secondaire(3)
    vue.secondaire(1).signaler_violation(volume_inconnu=False)
    horloge.instant = 120
    for budget in (racine, vue, racine.secondaire(2)):
        assert budget.compteur_fiable and budget.octets_consommes == 7
        with pytest.raises(AcquisitionInterdite):
            budget.verifier()
        with pytest.raises(AcquisitionInterdite):
            budget.echeance_unitaire(1)
        with pytest.raises(AcquisitionInterdite):
            budget.limite_lecture(1)
    racine.signaler_violation(volume_inconnu=True)
    vue.signaler_violation(volume_inconnu=False)
    assert not vue.compteur_fiable and racine._compteur.consommes == 7
    with pytest.raises(AcquisitionInterdite):
        _ = vue.octets_restants
    BudgetStockage.creer(horloge=horloge).verifier()
