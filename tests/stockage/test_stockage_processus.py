import errno
import json
import signal

import pytest

from labpilot.stockage.linux import stockage_blocs, stockage_local, stockage_montages
from labpilot.stockage import stockage_processus
from labpilot.stockage.stockage_budget import AcquisitionInterdite, BudgetStockage


pytestmark = pytest.mark.usefixtures("interdire_commandes_stockage")


@pytest.mark.parametrize("erreur,code", [
    (FileNotFoundError(), "outil_absent"), (PermissionError(), "permissions_insuffisantes"),
    (OSError(errno.ENOEXEC, "secret"), "format_non_supporte"), (OSError(errno.EIO, "secret"), "echec_commande"),
])
def test_erreurs_de_lancement_assainies(donnees_stockage, monkeypatch, erreur, code):
    chemins = []

    def executer(commande, **kwargs):
        chemins.append(commande[0])
        raise erreur

    monkeypatch.setattr(stockage_processus.subprocess, "Popen", executer)
    resultat = stockage_local.etat_blocs_locaux()
    assert resultat["statut"] == "indisponible" and code in donnees_stockage.codes(resultat)
    assert "secret" not in json.dumps(resultat)
    if code == "outil_absent":
        assert chemins == ["/usr/bin/lsblk", "/bin/lsblk", "/usr/sbin/lsblk", "/sbin/lsblk"]


@pytest.mark.parametrize("delai_flux", [True, False])
def test_delai_et_nettoyage_bornes(donnees_stockage, simuler_processus_stockage, delai_flux):
    processus, _, _ = simuler_processus_stockage(bloque=True, delai_flux=delai_flux)
    resultat = stockage_local.etat_blocs_locaux()
    assert "delai_depasse" in donnees_stockage.codes(resultat)
    assert processus.signaux_groupe == [(processus.pid, signal.SIGKILL)]
    assert processus.stdout.ferme and processus.stderr.ferme
    assert processus.attentes[-1] == 0.2
    assert len(processus.attentes) == (1 if delai_flux else 2)


@pytest.mark.parametrize("stdout,stderr", [(b"x", b"a" * 1024**2), (b"a" * (1024**2 + 1), b"")])
def test_plafond_combine_stdout_stderr(donnees_stockage, simuler_processus_stockage, stdout, stderr):
    processus, _, _ = simuler_processus_stockage(stdout, stderr)
    resultat = stockage_local.etat_blocs_locaux()
    assert "sortie_trop_grande" in donnees_stockage.codes(resultat)
    assert processus.signaux_groupe == [(processus.pid, signal.SIGKILL)]
    assert processus.stdout.ferme and processus.stderr.ferme


def test_sortie_a_la_limite(simuler_processus_stockage):
    contenu = b'{"blockdevices":[]}'
    simuler_processus_stockage(contenu.ljust(1024**2, b" "))
    resultat = stockage_local.etat_blocs_locaux()
    assert resultat["statut"] == "complete"


def test_processus_residuel_bloque_les_reprises_jusqua_recuperation(donnees_stockage, simuler_processus_stockage):
    processus, appels, _ = simuler_processus_stockage(bloque=True)
    resultat = stockage_local.etat_blocs_locaux()
    assert "delai_depasse" in donnees_stockage.codes(resultat)
    attentes = list(processus.attentes)
    for _ in range(3):
        resultat = stockage_local.etat_blocs_locaux()
        assert "processus_lsblk_residuel" in donnees_stockage.codes(resultat)
    assert len(appels) == 1 and processus.attentes == attentes
    assert len(processus.signaux_groupe) == 1
    processus.termine = True
    processus.groupe_residuel = True
    assert "processus_lsblk_residuel" in donnees_stockage.codes(stockage_local.etat_blocs_locaux())
    assert len(appels) == 1
    processus.groupe_residuel = False
    _, nouveaux_appels, _ = simuler_processus_stockage()
    assert stockage_local.etat_blocs_locaux()["statut"] == "complete"
    assert len(nouveaux_appels) == 1 and stockage_processus._PROCESSUS_RESIDUELS.get("lsblk") is None


def test_collecte_concurrente_refusee_sans_lancer_de_processus(donnees_stockage, ):
    with stockage_processus._VERROU_LSBLK:
        resultat = stockage_local.etat_blocs_locaux()
    assert "collecte_lsblk_en_cours" in donnees_stockage.codes(resultat)


def test_nettoyage_malgre_erreur_de_lecture_et_fermeture(donnees_stockage, simuler_processus_stockage, monkeypatch):
    processus, _, _ = simuler_processus_stockage()

    def echec(*args):
        raise OSError("contenu privé")

    monkeypatch.setattr(stockage_processus.os, "read", echec)
    monkeypatch.setattr(processus.stdout, "close", echec)
    resultat = stockage_local.etat_blocs_locaux()
    assert "echec_commande" in donnees_stockage.codes(resultat)
    assert "privé" not in json.dumps(resultat)
    assert processus.stderr.ferme and processus.signaux_groupe == [(processus.pid, signal.SIGKILL)]
    assert processus.attentes == [0.2] and stockage_processus._PROCESSUS_RESIDUELS.get("lsblk") is None


def test_groupe_present_apres_recuperation_du_leader_n_est_pas_signale(donnees_stockage, simuler_processus_stockage):
    processus, appels, _ = simuler_processus_stockage()
    processus.groupe_residuel = True
    assert stockage_local.etat_blocs_locaux()["statut"] == "complete"
    assert processus.termine and processus.verifications_groupe == [processus.pid]
    assert stockage_processus._PROCESSUS_RESIDUELS.get("lsblk") is processus
    assert "processus_lsblk_residuel" in donnees_stockage.codes(stockage_local.etat_blocs_locaux())
    assert processus.signaux_groupe == [] and not processus.tue and len(appels) == 1
    assert processus.verifications_groupe == [processus.pid, processus.pid]
    _, nouveaux_appels, _ = simuler_processus_stockage()
    assert stockage_local.etat_blocs_locaux()["statut"] == "complete"
    assert stockage_processus._PROCESSUS_RESIDUELS.get("lsblk") is None and len(nouveaux_appels) == 1


def test_nettoyage_sans_signal_si_le_pid_n_est_plus_celui_d_un_enfant(donnees_stockage, simuler_processus_stockage):
    processus, _, _ = simuler_processus_stockage(delai_flux=True)
    processus.enfant_recuperable = False
    processus.groupe_residuel = True
    resultat = stockage_local.etat_blocs_locaux()
    assert "delai_depasse" in donnees_stockage.codes(resultat)
    assert processus.signaux_groupe == [] and not processus.tue
    assert processus.verifications_groupe == [processus.pid]
    assert stockage_processus._PROCESSUS_RESIDUELS.get("lsblk") is processus


@pytest.mark.parametrize("famille,code", [
    ("lsblk", "processus_lsblk_residuel"), ("findmnt", "processus_findmnt_residuel"),
    ("fstatvfs", "mesure_processus_residuel"),
])
@pytest.mark.parametrize("phase,exception", [("lecture", KeyboardInterrupt), ("lecture", RuntimeError),
                                             ("nettoyage", KeyboardInterrupt)])
def test_processus_suivi_malgre_une_interruption(simuler_processus_stockage, monkeypatch, famille, code, phase, exception):
    processus, appels, _ = simuler_processus_stockage(bloque=True)
    groupes = {"42": {"candidats": [{"id": "42", "parent": "42", "appareil": "8:0", "racine": "/",
                                    "cible": "/", "type_fs": "ext4"}]}}
    collecter = {
        "lsblk": stockage_blocs._collecter_lsblk,
        "findmnt": stockage_montages._collecter_findmnt,
        "fstatvfs": lambda: stockage_montages._mesures_systemes(groupes)["42"],
    }[famille]
    arret = exception("interruption simulée")

    def interrompre(*args):
        raise arret

    if phase == "lecture":
        monkeypatch.setattr(stockage_processus, "_lire_flux", interrompre)
    else:
        monkeypatch.setattr(stockage_processus, "_nettoyer_processus", interrompre)
    with pytest.raises(exception) as erreur:
        collecter()
    assert erreur.value is arret
    assert stockage_processus._PROCESSUS_RESIDUELS[famille] is processus
    assert collecter() == (None, code) and len(appels) == 1
    if phase == "lecture":
        assert processus.stdout.ferme and processus.stderr.ferme
        assert processus.attentes == [0.2]


class Horloge:
    instant = 100.0

    def __call__(self):
        return self.instant


@pytest.fixture
def horloge():
    return Horloge()


def _lancer(budget, echeance=102.0, plafond=1024**2, **options):
    with stockage_processus._VERROU_LSBLK:
        return stockage_processus._executer_processus(
            "lsblk", ("/usr/bin/lsblk", "/bin/lsblk"), ("--json",), echeance, plafond, budget=budget, **options,
        )


@pytest.mark.parametrize("duree,capacite,echeance,code", [
    (0, 0, 102, "budget_global_temps_epuise"),
    (0.1, 10, 102, "reserve_nettoyage_insuffisante"),
    (0.2, 10, 102, "reserve_nettoyage_insuffisante"),
    (18, 0, 102, "budget_global_volume_epuise"),
    (18, 10, 100, "delai_depasse"),
])
def test_refus_avant_creation(horloge, duree, capacite, echeance, code):
    budget = BudgetStockage.creer(duree, capacite=capacite, horloge=horloge)
    assert _lancer(budget, echeance) == (None, None, None, code)
    assert budget.octets_consommes == 0


@pytest.mark.parametrize("duree,echeance,attente,code", [
    (1, 102, 0.8, "budget_global_temps_epuise"),
    (18, 100.5, 0.5, "delai_depasse"),
    (18, 110, 2, "delai_depasse"),
    (1, 100.6, 0.6, "delai_depasse"),
    (1, 100.8, 0.8, "budget_global_temps_epuise"),
])
def test_limite_effective_sans_double_reserve(
    simuler_processus_stockage, horloge, duree, echeance, attente, code,
):
    budget = BudgetStockage.creer(duree, horloge=horloge)
    processus, _, _ = simuler_processus_stockage(b"prive", bloque=True)
    assert _lancer(budget, echeance) == (None, None, None, code)
    assert processus.attentes == pytest.approx([attente, 0.2])
    assert processus.stdout.ferme and processus.stderr.ferme
    assert processus.signaux_groupe == [(processus.pid, signal.SIGKILL)]
    assert budget.echeance == 100 + duree
    assert budget.octets_consommes == 5


@pytest.mark.parametrize("erreur,code", [
    (PermissionError("prive"), "permissions_insuffisantes"),
    (OSError("prive"), "echec_commande"),
    (FileNotFoundError("prive"), "budget_global_temps_epuise"),
])
def test_lancement_refuse_ou_recherche_expiree(monkeypatch, horloge, erreur, code):
    budget = BudgetStockage.creer(1, horloge=horloge)
    appels = []

    def lancer(*args, **kwargs):
        appels.append(args)
        if isinstance(erreur, FileNotFoundError):
            horloge.instant = 101
        raise erreur

    monkeypatch.setattr(stockage_processus.subprocess, "Popen", lancer)
    assert _lancer(budget) == (None, None, None, code)
    assert len(appels) == 1
    assert not stockage_processus._PROCESSUS_RESIDUELS


@pytest.mark.parametrize("phase", ["lancement", "selecteur", "lecture", "attente"])
def test_expiration_pendant_operation(monkeypatch, simuler_processus_stockage, horloge, phase):
    budget = BudgetStockage.creer(1, horloge=horloge)
    processus, _, lectures = simuler_processus_stockage(b"abc", b"de")
    operations = {
        "lancement": (stockage_processus.subprocess, "Popen"),
        "selecteur": (stockage_processus.selectors.DefaultSelector, "select"),
        "lecture": (stockage_processus.os, "read"),
        "attente": (processus, "wait"),
    }
    cible, nom = operations[phase]
    operation = getattr(cible, nom)
    tentatives = []

    def expirer(*args, **kwargs):
        resultat = operation(*args, **kwargs)
        horloge.instant = 101
        return resultat

    monkeypatch.setattr(cible, nom, expirer)
    assert _lancer(budget, au_lancement=lambda: tentatives.append(1)) == (
        None, None, None, "budget_global_temps_epuise",
    )
    assert tentatives == [1]
    assert budget.octets_consommes == {"lecture": 3, "attente": 5}.get(phase, 0)
    if phase in {"lancement", "selecteur"}:
        assert not lectures
    if phase == "lecture":
        assert list(lectures) == [10]
    assert processus.stdout.ferme and processus.stderr.ferme
    if phase == "attente":
        assert processus.termine and not processus.signaux_groupe and not processus.tue
    else:
        assert processus.attentes == [0.2]
        assert processus.signaux_groupe == [(processus.pid, signal.SIGKILL)]


def test_selecteur_recalcule_le_reste(monkeypatch, simuler_processus_stockage, horloge):
    budget = BudgetStockage.creer(1, horloge=horloge)
    processus, _, _ = simuler_processus_stockage(b"abc")
    selecteur = stockage_processus.selectors.DefaultSelector
    selection = selecteur.select
    attentes = []

    def avancer(self, timeout):
        attentes.append(timeout)
        horloge.instant += 0.25
        return selection(self, timeout)

    monkeypatch.setattr(selecteur, "select", avancer)
    assert _lancer(budget) == (b"abc", b"", 0, None)
    assert attentes == pytest.approx([0.8, 0.55])
    assert processus.attentes == pytest.approx([0.3])


@pytest.mark.parametrize("sortie", [b"abc", b"abcdef"])
def test_limite_globale_sans_octet_temoin(simuler_processus_stockage, horloge, sortie):
    budget = BudgetStockage.creer(capacite=3, horloge=horloge)
    processus, appels, lectures = simuler_processus_stockage(sortie, b"prive")
    echec = (None, None, None, "budget_global_volume_epuise")
    assert _lancer(budget) == echec
    assert budget.octets_consommes == 3
    assert lectures == {10: [3]}
    assert processus.stdout.ferme and processus.stderr.ferme
    assert processus.signaux_groupe == [(processus.pid, signal.SIGKILL)]
    assert _lancer(budget) == echec
    assert len(appels) == 1


@pytest.mark.parametrize("capacite,stderr,code", [
    (5, b"de", "budget_global_volume_epuise"),
    (6, b"de", None),
    (6, b"def", "sortie_trop_grande"),
    (20, b"defg", "sortie_trop_grande"),
])
def test_plafonds_combines(simuler_processus_stockage, horloge, capacite, stderr, code):
    budget = BudgetStockage.creer(capacite=capacite, horloge=horloge)
    _, _, lectures = simuler_processus_stockage(b"abc", stderr)
    resultat = _lancer(budget, plafond=5)
    assert resultat == ((None, None, None, code) if code else (b"abc", b"de", 0, None))
    assert budget.octets_consommes == min(3 + len(stderr), 6)
    assert lectures[11][0] == min(3, capacite - 3)
    if code is None:
        assert lectures == {10: [6, 1], 11: [3, 1]}


def test_debit_cumule_meme_apres_rejet(simuler_processus_stockage, horloge):
    budget = BudgetStockage.creer(capacite=10, horloge=horloge)
    simuler_processus_stockage(b"\xff", b"erreur", retour=1)
    assert _lancer(budget) == (b"\xff", b"erreur", 1, None)
    assert budget.octets_consommes == 7
    _, _, lectures = simuler_processus_stockage(b"x", b"yzz")
    assert _lancer(budget)[3] == "budget_global_volume_epuise"
    assert lectures == {10: [3], 11: [2]}
    assert budget.octets_consommes == 10


def test_blocs_de_lecture_et_plafond_historique(simuler_processus_stockage, horloge):
    budget = BudgetStockage.creer(horloge=horloge)
    _, _, lectures = simuler_processus_stockage(b"x" * (1024**2 + 2))
    assert _lancer(budget, plafond=2 * 1024**2)[3] == "sortie_trop_grande"
    assert lectures[10] == [65536] * 16 + [1]
    assert budget.octets_consommes == 1024**2 + 1


def test_erreur_apres_lecture_partielle(monkeypatch, simuler_processus_stockage, horloge):
    budget = BudgetStockage.creer(horloge=horloge)
    processus, _, _ = simuler_processus_stockage(b"prive")
    lire = stockage_processus.os.read

    def interrompre(fd, taille):
        if fd == 11:
            raise OSError("prive")
        return lire(fd, taille)

    monkeypatch.setattr(stockage_processus.os, "read", interrompre)
    assert _lancer(budget) == (None, None, None, "echec_commande")
    assert budget.octets_consommes == 5
    assert processus.stdout.ferme and processus.stderr.ferme
    assert processus.attentes == [0.2]


def test_residuel_bloque_meme_un_nouveau_budget(simuler_processus_stockage, horloge):
    processus, appels, lectures = simuler_processus_stockage(b"abc", bloque=True)
    assert _lancer(BudgetStockage.creer(capacite=1, horloge=horloge))[3] == "budget_global_volume_epuise"
    assert stockage_processus._PROCESSUS_RESIDUELS["lsblk"] is processus
    assert _lancer(BudgetStockage.creer(horloge=horloge))[3] == "processus_residuel"
    assert len(appels) == 1 and lectures == {10: [1]}
    assert processus.attentes == [0.2]


@pytest.mark.parametrize("avec_budget", [False, True])
@pytest.mark.parametrize("plafond", [
    -2, -1, 0, True, False, 4096.0, 1.5, float("nan"), float("inf"), -float("inf"), "4096", None,
])
def test_plafond_invalide_sans_effet(monkeypatch, simuler_processus_stockage, horloge, avec_budget, plafond):
    monkeypatch.setattr(stockage_processus.time, "monotonic", horloge)
    budget = BudgetStockage.creer(horloge=horloge) if avec_budget else None
    _, appels, lectures = simuler_processus_stockage()
    notifications = []
    resultat = _lancer(budget, plafond=plafond, au_lancement=lambda: notifications.append(1))
    assert resultat == (None, None, None, "echec_commande")
    assert not appels and not notifications and not lectures
    if budget is not None:
        assert budget.octets_consommes == 0


@pytest.mark.parametrize("avec_budget", [False, True])
@pytest.mark.parametrize("plafond", [4096, 1024**2])
def test_plafond_valide_exact(monkeypatch, simuler_processus_stockage, horloge, avec_budget, plafond):
    monkeypatch.setattr(stockage_processus.time, "monotonic", horloge)
    budget = BudgetStockage.creer(horloge=horloge) if avec_budget else None
    sortie = b"x" * (plafond - 1)
    simuler_processus_stockage(sortie, b"y")
    assert _lancer(budget, plafond=plafond) == (sortie, b"y", 0, None)
    if budget is not None:
        assert budget.octets_consommes == plafond


@pytest.mark.parametrize("duree,code", [
    (0, "delai_depasse"), (0.5, "delai_depasse"), (1, "budget_global_temps_epuise"),
])
def test_racine_et_limite_locale(simuler_processus_stockage, horloge, duree, code):
    horloge.instant = 42
    racine = BudgetStockage.creer(1, horloge=horloge)
    locale = racine.secondaire(duree)
    limite = min(locale.echeance, racine.echeance_unitaire(2, reserve=0.2))
    processus, appels, _ = simuler_processus_stockage(b"", bloque=True)
    assert _lancer(racine, echeance=limite)[3] == code
    assert racine.temps_restant() == 1
    if duree:
        assert processus.attentes == pytest.approx([min(duree, 0.8), 0.2])
    else:
        assert not appels


@pytest.mark.parametrize("expiration,plafond,capacite,code", [
    (100.5, 3, 3, "delai_depasse"),
    (101, 3, 3, "budget_global_temps_epuise"),
    (101, 2, 4, "budget_global_temps_epuise"),
    (101, 2, 3, "budget_global_temps_epuise"),
    (100, 2, 3, "sortie_trop_grande"),
])
def test_priorite_apres_debit(monkeypatch, simuler_processus_stockage, horloge, expiration, plafond, capacite, code):
    budget = BudgetStockage.creer(1, capacite=capacite, horloge=horloge)
    _, appels, lectures = simuler_processus_stockage(b"abc", b"d")
    lire = stockage_processus.os.read

    def avancer(fd, taille):
        bloc = lire(fd, taille)
        horloge.instant = expiration
        return bloc

    monkeypatch.setattr(stockage_processus.os, "read", avancer)
    limite = 100.5 if expiration == 100.5 else 102
    assert _lancer(budget, limite, plafond) == (None, None, None, code)
    assert budget.octets_consommes == 3
    if expiration < 101:
        assert budget.octets_restants == 0 and budget.temps_restant() > 0
        assert _lancer(budget)[3] == "budget_global_volume_epuise"
    assert len(appels) == 1 and lectures == {10: [3]}


def test_nettoyage_tardif_preserve_resultat(monkeypatch, simuler_processus_stockage, horloge):
    budget = BudgetStockage.creer(1, horloge=horloge)
    processus, appels, _ = simuler_processus_stockage(b"abc", b"de")
    nettoyer = stockage_processus._nettoyer_processus

    def depasser(enfant, termine):
        assert termine and enfant.termine and horloge.instant < 100.8
        horloge.instant = 101.1
        return nettoyer(enfant, termine)

    monkeypatch.setattr(stockage_processus, "_nettoyer_processus", depasser)
    assert _lancer(budget) == (b"abc", b"de", 0, None)
    assert processus.stdout.ferme and processus.stderr.ferme
    assert not processus.signaux_groupe and not stockage_processus._PROCESSUS_RESIDUELS
    assert _lancer(budget)[3] == "budget_global_temps_epuise"
    assert len(appels) == 1 and budget.octets_consommes == 5


@pytest.mark.parametrize("avant", [True, False])
def test_violation_interdit_lancement_ou_lecture(simuler_processus_stockage, horloge, avant):
    budget = BudgetStockage.creer(horloge=horloge)
    enfant, appels, lectures = simuler_processus_stockage()

    def bloquer():
        budget.signaler_violation(volume_inconnu=False)

    if avant:
        bloquer()
    with pytest.raises(AcquisitionInterdite):
        _lancer(budget, au_lancement=bloquer)
    assert len(appels) == int(not avant) and not lectures
    if not avant:
        assert enfant.stdout.ferme and enfant.stderr.ferme and enfant.attentes == [0.2]
