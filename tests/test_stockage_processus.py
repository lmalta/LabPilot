import errno
import json
import signal

import pytest

from labpilot import stockage_blocs, stockage_local, stockage_montages, stockage_processus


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
