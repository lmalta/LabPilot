"""Fixtures de simulation utilisées par les suites du stockage Linux."""

import json
import os
import subprocess
from collections import defaultdict
from functools import partial
from types import SimpleNamespace

import pytest

from labpilot.stockage.linux import stockage_blocs, stockage_local, stockage_lvm, stockage_montages
from labpilot.stockage import stockage_processus
from labpilot.stockage.zfs import stockage_zfs, stockage_zfs_datasets, stockage_zfs_topologie


@pytest.fixture
def interdire_commandes_stockage(monkeypatch):
    def interdit(*args, **kwargs):
        pytest.fail("Ce test doit simuler les processus du stockage Linux.")

    monkeypatch.setattr(stockage_processus.subprocess, "Popen", interdit)
    monkeypatch.setattr(stockage_processus, "_PROCESSUS_RESIDUELS", {})


class FluxSimule:
    def __init__(self, fd):
        self.fd = fd
        self.ferme = False

    def close(self):
        self.ferme = True


class ProcessusSimule:
    def __init__(self, retour, bloque):
        self.stdout = FluxSimule(10)
        self.stderr = FluxSimule(11)
        self.retour = retour
        self.bloque = bloque
        self.attentes = []
        self.termine = False
        self.tue = False
        self.pid = 1234
        self.signaux_groupe = []
        self.groupe_residuel = False
        self.verifications_groupe = []
        self.enfant_recuperable = True

    def wait(self, *, timeout):
        self.attentes.append(timeout)
        if self.bloque:
            raise subprocess.TimeoutExpired("lsblk fictif", timeout)
        self.termine = True
        return self.retour

    def poll(self):
        return self.retour if self.termine else None

    def kill(self):
        self.tue = True


def _simuler_processus(monkeypatch, stdout=b'{"blockdevices":[]}', stderr=b"", retour=0, *, bloque=False, delai_flux=False):
    processus = ProcessusSimule(retour, bloque)
    flux = {10: bytearray(stdout), 11: bytearray(stderr)}
    appels = []
    tailles_lectures = defaultdict(list)

    class Selecteur:
        def __init__(self):
            self.actifs = {}

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def register(self, fichier, evenements, donnees):
            self.actifs[fichier.fd] = SimpleNamespace(fd=fichier.fd, fileobj=fichier, data=donnees)

        def unregister(self, fichier):
            del self.actifs[fichier.fd]

        def get_map(self):
            return self.actifs

        def select(self, timeout):
            assert 0 < timeout <= 2
            return [] if delai_flux else [(cle, 1) for cle in self.actifs.values()]

    def lire(fd, taille):
        tailles_lectures[fd].append(taille)
        donnees = flux[fd][:taille]
        del flux[fd][:taille]
        return donnees

    def executer(*args, **kwargs):
        appels.append((args, kwargs))
        return processus

    def signaler_groupe(pid, signal_recu):
        if signal_recu == 0:
            processus.verifications_groupe.append(pid)
            if processus.groupe_residuel:
                return
            raise ProcessLookupError
        processus.signaux_groupe.append((pid, signal_recu))

    def verifier_enfant(type_id, pid, options):
        assert (type_id, pid, options) == (os.P_PID, processus.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        if not processus.enfant_recuperable or processus.termine:
            raise ChildProcessError

    monkeypatch.setattr(stockage_processus.subprocess, "Popen", executer)
    monkeypatch.setattr(stockage_processus.selectors, "DefaultSelector", Selecteur)
    monkeypatch.setattr(stockage_processus, "os", SimpleNamespace(
        read=lire, killpg=signaler_groupe, waitid=verifier_enfant,
        P_PID=os.P_PID, WEXITED=os.WEXITED, WNOHANG=os.WNOHANG, WNOWAIT=os.WNOWAIT,
    ))
    return processus, appels, tailles_lectures


def bloc(nom="sda", identifiant="8:0", genre="disk", **attributs):
    return {
        "name": nom, "kname": nom, "maj:min": identifiant, "type": genre, "size": 1024,
        "model": None, "rm": False, "ro": False, "pkname": None, **attributs,
    }


def ressources(resultat):
    return {r["identite"]["identifiant_natif"]: r for r in resultat["sections"]["blocs"]["ressources"]}


def liens(ressource):
    return ressource["relations"]["valeur"]


def codes(resultat):
    return {d["code"] for d in resultat["diagnostics"]}


def index_section(resultat, section):
    return {r["identite"]["identifiant_natif"]: r for r in resultat["sections"][section]["ressources"]}


@pytest.fixture
def simuler_processus_stockage(monkeypatch):
    return partial(_simuler_processus, monkeypatch)


_ZFS_VIDE = (
    {},
    {},
    {"stdout": json.dumps({"output_version": {"command": "zpool status", "vers_major": 0, "vers_minor": 1},
                           "pools": {}}).encode()},
)


@pytest.fixture
def simuler_rapports_zfs(monkeypatch, interdire_commandes_stockage):
    """Associe chaque lancement à ses propres flux et vérifie la commande attendue."""
    def simuler(rapports=_ZFS_VIDE, *, collecteurs=(stockage_zfs, stockage_zfs_datasets, stockage_zfs_topologie)):
        sequence = iter(zip(collecteurs, rapports, strict=True))
        appels = []
        processus = []

        def executer(*args, **kwargs):
            collecteur, rapport = next(sequence, (None, None))
            assert collecteur is not None, "Lancement inattendu après les commandes simulées."
            assert args == ((collecteur._EXECUTABLES[0], *collecteur._ARGUMENTS),)
            assert kwargs["shell"] is False
            appels.append(args[0])
            if isinstance(rapport, str):
                raise OSError(rapport)
            if isinstance(rapport, BaseException):
                raise rapport
            enfant, _, _ = _simuler_processus(monkeypatch, **{"stdout": b"", **rapport})
            processus.append(enfant)
            lancer_simulation = stockage_processus.subprocess.Popen
            monkeypatch.setattr(stockage_processus.subprocess, "Popen", executer)
            return lancer_simulation(*args, **kwargs)

        monkeypatch.setattr(stockage_processus.subprocess, "Popen", executer)
        return appels, processus

    return simuler


@pytest.fixture
def zfs_vide(simuler_rapports_zfs):
    def simuler():
        simuler_rapports_zfs()

    return simuler


@pytest.fixture
def donnees_stockage():
    return SimpleNamespace(bloc=bloc, ressources=ressources, liens=liens, codes=codes, index_section=index_section)


def _simuler_montages(donnees_stockage, monkeypatch, lignes, *, sonde=None, diagnostic=None, blocs=None):
    monkeypatch.setattr(stockage_blocs, "_collecter_lsblk", lambda *, budget: ([donnees_stockage.bloc()] if blocs is None else blocs, None))
    monkeypatch.setattr(stockage_montages, "_collecter_findmnt", lambda *, budget: (lignes, diagnostic))
    monkeypatch.setattr(stockage_lvm, "_rapports_lvm", lambda *, budget: dict.fromkeys(("pv", "vg", "lv"), ([], None)))
    if sonde is not None:
        monkeypatch.setattr(stockage_montages, "_mesurer_montage", sonde)
    return stockage_local.etat_stockage_local()


@pytest.fixture
def simuler_montages_stockage(donnees_stockage, monkeypatch, zfs_vide):
    def simuler(*args, **kwargs):
        zfs_vide()
        return _simuler_montages(donnees_stockage, monkeypatch, *args, **kwargs)

    return simuler
