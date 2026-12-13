"""Échéances SMART testées avec une horloge et des opérations passives simulées."""

from math import inf, nextafter

import pytest

from labpilot.stockage import stockage_processus as superviseur
from labpilot.stockage.stockage_budget import BudgetStockage
from labpilot.stockage.smart.stockage_smart_budget import BudgetSmart, BudgetSmartEpuise, consultation_bornee
from tests.stockage.smart.test_stockage_smart_collecte import (
    _ATA, _VERSION, ata, enveloppe, identite, interdire_acces_reels, lancer_collecte,
    rapport, simuler_commandes, trois_identites,
)


def _verrou_libre():
    assert superviseur._VERROU_SMART.acquire(blocking=False)
    superviseur._VERROU_SMART.release()


def test_echeance_deja_epuisee_ne_consulte_pas_l_hote(simuler_commandes, lancer_collecte):
    def interdit():
        pytest.fail("Aucune consultation hôte après l’échéance.")

    trace = simuler_commandes([])
    assert lancer_collecte(indices={"/sys/hypervisor/type": interdit}, echeance=100).code == "budget_epuise"
    assert trace.recherches == []
    _verrou_libre()


@pytest.mark.parametrize("echec_lecture", [False, True])
def test_consultation_hote_interrompue_a_echeance(simuler_commandes, lancer_collecte, echec_lecture):
    trace = simuler_commandes([])

    def trop_long():
        trace.horloge.temps += 0.6
        if echec_lecture:
            raise OSError("information interne")
        return None

    def interdit():
        pytest.fail("Aucun second indice après l’échéance.")

    resultat = lancer_collecte(
        indices={"/sys/hypervisor/type": trop_long, "/run/systemd/container": interdit},
        echeance=100.5,
    )
    assert resultat.code == "budget_epuise" and not trace.recherches
    _verrou_libre()


def test_consultation_initiale_coupe_avant_de_consulter_le_noeud(
    simuler_commandes, lancer_collecte, ata, monkeypatch,
):
    trace = simuler_commandes([{"document": enveloppe(_VERSION)}])
    readlink = ata.readlink

    def trop_long(chemin):
        trace.horloge.temps = 101.8
        return readlink(chemin)

    ata.appels.clear()
    monkeypatch.setattr(ata, "readlink", trop_long)
    resultat = lancer_collecte(echeance=102)
    assert [lecture.code for lecture in resultat.lectures] == ["budget_epuise"]
    assert [op for op, _ in ata.appels] == ["readlink"]
    assert [arguments for _, arguments, _ in trace.appels] == [_VERSION]
    _verrou_libre()


def test_reserve_finale_manquante_empeche_le_lancement(simuler_commandes, lancer_collecte, ata):
    trace = simuler_commandes([{"document": enveloppe(_VERSION), "duree": 1.65}])
    ata.appels.clear()
    resultat = lancer_collecte(echeance=102)
    assert [lecture.code for lecture in resultat.lectures] == ["budget_epuise"]
    assert ata.appels == []
    assert [arguments for _, arguments, _ in trace.appels] == [_VERSION]
    _verrou_libre()


@pytest.mark.parametrize("phase", ["avant", "pendant"])
def test_verification_finale_incomplete_invalide_les_mesures_et_arrete_le_lot(
    simuler_commandes, lancer_collecte, trois_identites, ata, monkeypatch, phase,
):
    trace = None
    apres_commande = False
    readlink = ata.readlink
    operations_finales = []

    def susciter_expiration():
        nonlocal apres_commande
        apres_commande = True
        if phase == "avant":
            trace.horloge.temps = 102

    def consulter(chemin):
        if apres_commande:
            operations_finales.append(chemin)
            trace.horloge.temps = 102
        return readlink(chemin)

    monkeypatch.setattr(ata, "readlink", consulter)
    trace = simuler_commandes([
        {"document": enveloppe(_VERSION)},
        {"document": rapport(temperature={"current": 23}), "avant_retour": susciter_expiration},
    ])
    resultat = lancer_collecte(identites=trois_identites, echeance=102)
    assert [lecture.code for lecture in resultat.lectures] == ["identite_finale_incomplete", "budget_epuise"]
    assert all(lecture.temperature_celsius is None for lecture in resultat.lectures)
    assert len(operations_finales) == (0 if phase == "avant" else 1)
    assert [arguments for _, arguments, _ in trace.appels] == [_VERSION, _ATA]
    assert all(processus.stdout.ferme and processus.stderr.ferme for processus in trace.processus)
    _verrou_libre()


def test_analyse_de_version_comptee_dans_le_budget(simuler_commandes, lancer_collecte, monkeypatch, ata):
    from labpilot.stockage.smart import stockage_smart_collecte as collecte

    trace = simuler_commandes([{"document": enveloppe(_VERSION)}])
    verifier = collecte.verifier_version

    def analyse_longue(*arguments):
        resultat = verifier(*arguments)
        trace.horloge.temps += 2.5
        return resultat

    monkeypatch.setattr(collecte, "verifier_version", analyse_longue)
    ata.appels.clear()
    resultat = lancer_collecte(echeance=102)
    assert resultat.code == "budget_epuise" and not resultat.lectures
    assert [arguments for _, arguments, _ in trace.appels] == [_VERSION]
    assert ata.appels == []
    _verrou_libre()


def test_adaptateur_smart_fenetre_unique():
    temps = [100]
    racine = BudgetStockage.creer(horloge=lambda: temps[0])
    budget = BudgetSmart(racine=racine)
    assert budget.racine is racine and budget.horloge is racine.horloge
    assert budget.echeance_locale == budget.echeance == 104
    assert budget.echeance_commande() == 102
    temps[0] = 103
    assert budget.echeance_commande() == 103.8
    assert budget.echeance_commande(identite_finale=True) == 103.6
    temps[0] = 104
    with pytest.raises(BudgetSmartEpuise, match="^budget_epuise$"):
        budget.verifier()
    assert racine.temps_restant() == 14


def test_adaptateur_smart_compteur_partage():
    racine = BudgetStockage.creer(capacite=7, horloge=lambda: 0)
    racine.consommer(5)
    budget = BudgetSmart(racine=racine)
    with consultation_bornee(budget):
        budget.racine.consommer(2)
    assert racine.octets_consommes == 7
    with pytest.raises(BudgetSmartEpuise, match="budget_global_volume_epuise"):
        budget.echeance_commande()


@pytest.mark.parametrize("fin", [1, 4])
def test_adaptateur_smart_racine_prioritaire(fin):
    temps = [0]
    budget = BudgetSmart(racine=BudgetStockage(fin, capacite=0, horloge=lambda: temps[0]))
    assert budget.echeance == fin and budget.echeance_locale == 4
    temps[0] = fin
    with pytest.raises(BudgetSmartEpuise, match="budget_global_temps_epuise"):
        budget.verifier_acquisition()


@pytest.mark.parametrize("ata,reserve,code", [
    (False, 0.2, "reserve_nettoyage_insuffisante"), (True, 0.4, "budget_epuise"),
])
def test_adaptateur_smart_reserves(ata, reserve, code):
    for fin in (nextafter(reserve, 0), reserve):
        budget = BudgetSmart(racine=BudgetStockage(fin, horloge=lambda: 0))
        with pytest.raises(BudgetSmartEpuise, match=code):
            budget.echeance_commande(identite_finale=ata)
    fin = nextafter(reserve, inf)
    racine = BudgetStockage(fin, horloge=lambda: 0)
    budget = BudgetSmart(racine=racine)
    travail = budget.echeance_commande(identite_finale=ata)
    assert 0 < travail == fin - reserve
    assert min(travail, racine.echeance_unitaire(2, reserve=0.2)) == travail


def test_adaptateur_smart_historique_et_horloge_unique():
    horloge = lambda: 10
    budget = BudgetSmart(12, horloge)
    assert budget.racine is None and budget.echeance == 12
    budget.verifier()
    racine = BudgetStockage(12, horloge=horloge)
    with pytest.raises(ValueError):
        BudgetSmart(12, horloge, racine=racine)


def test_contextes_identite_imbriques_et_isoles():
    horloge = lambda: 0
    a, b = BudgetSmart(0.3, horloge), BudgetSmart(0.3, horloge)
    assert a == b and a is not b
    with a.identite_initiale():
        b.verifier()
        with pytest.raises(RuntimeError):
            with b.identite_initiale():
                for budget in (a, b):
                    with pytest.raises(BudgetSmartEpuise):
                        budget.verifier()
                raise RuntimeError
        b.verifier()
        with pytest.raises(BudgetSmartEpuise):
            a.verifier()
    a.verifier()


@pytest.mark.parametrize("fin,code", [
    (0, "budget_global_temps_epuise"), (0.2, "reserve_nettoyage_insuffisante"),
    (nextafter(0.2, inf), "budget_epuise"), (0.4, "budget_epuise"),
])
def test_cause_reserve_identite_initiale(fin, code):
    budget = BudgetSmart(racine=BudgetStockage(fin, horloge=lambda: 0))
    with budget.identite_initiale(), pytest.raises(BudgetSmartEpuise) as erreur:
        budget.verifier()
    assert erreur.value.code == code
