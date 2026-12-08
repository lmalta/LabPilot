"""Échéances SMART testées avec une horloge et des opérations passives simulées."""

import pytest

from labpilot import stockage_processus as superviseur
from test_stockage_smart_collecte import (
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
    from labpilot import stockage_smart_collecte as collecte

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
