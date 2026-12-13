"""Contrôles manuels exercés exclusivement sur des fichiers et réponses fictifs."""

import io
import json
import os
from contextlib import contextmanager
from email.message import Message
from pathlib import Path
import runpy
import socket
import ssl
import sys
from unittest.mock import patch
from types import SimpleNamespace
import urllib.error
import urllib.request
from urllib.response import addinfourl

import pytest


DOSSIER = Path(__file__).resolve().parents[2] / "tests-env"
CONFIG = """HOME_ASSISTANT_URL=https://ha.example.test
HOME_ASSISTANT_TOKEN=fictif-ha
PROXMOX_URL=https://pve.example.test:8006
PROXMOX_TOKEN_ID=test@pve!lecture
PROXMOX_TOKEN_SECRET=fictif-pve
"""


@contextmanager
def isoler_imports():
    # Le script insère sa racine dans sys.path et importe « commun » par nom court.
    with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules), pytest.MonkeyPatch.context() as mp:
        mp.setenv("PYTHON_DOTENV_DISABLED", "1")
        mp.delenv("SSLKEYLOGFILE", raising=False)
        mp.setenv("HOME_ASSISTANT_URL", "https://ignore.example.test")
        sys.modules.pop("commun", None)
        # Éviter de lier de nouveaux sous-modules aux packages LabPilot du processus hôte.
        for nom in tuple(sys.modules):
            if nom == "labpilot" or nom.startswith("labpilot."):
                del sys.modules[nom]
        sys.path.insert(0, str(DOSSIER))
        import commun

        yield commun


def test_restauration_apres_exception(monkeypatch):
    precedent = object()
    monkeypatch.setitem(sys.modules, "commun", precedent)
    monkeypatch.delenv("PYTHON_DOTENV_DISABLED", raising=False)
    monkeypatch.setenv("HOME_ASSISTANT_URL", "https://avant.example.test")
    chemin = sys.path.copy()
    with pytest.raises(RuntimeError, match="simulation"):
        with isoler_imports() as module:
            assert Path(module.__file__) == DOSSIER / "commun.py"
            sys.path.insert(0, "racine-fictive")
            os.environ["PYTHON_DOTENV_DISABLED"] = "1"
            raise RuntimeError("simulation")
    assert sys.modules["commun"] is precedent
    assert "PYTHON_DOTENV_DISABLED" not in os.environ
    assert sys.path == chemin
    assert os.environ["HOME_ASSISTANT_URL"] == "https://avant.example.test"


@pytest.fixture
def module_isole():
    with isoler_imports() as module:
        yield module


@pytest.fixture
def simulation(tmp_path, monkeypatch, capsys, module_isole):
    def interdit(*args, **kwargs):
        pytest.fail("Accès externe inattendu")

    monkeypatch.setattr(socket, "getaddrinfo", interdit)
    monkeypatch.setattr(socket, "socket", interdit)
    monkeypatch.setattr(urllib.request, "getproxies", interdit)
    commun = module_isole
    monkeypatch.setattr(commun, "RACINE", tmp_path)
    fichier = tmp_path / ".env"
    fichier.write_text(CONFIG)
    fichier.chmod(0o600)
    monkeypatch.chdir(DOSSIER)
    monkeypatch.setattr(commun.pwd, "getpwuid", lambda uid: SimpleNamespace(pw_name="ubuntu"))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: "OUI")
    monkeypatch.setattr(commun.os.path, "isfile", lambda chemin: True)
    monkeypatch.setattr(ssl, "create_default_context", lambda **kw: ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
    trace = SimpleNamespace(commun=commun, fichier=fichier, appels=[], statut=200, erreur=None)

    def ouvrir(handler, connexion, requete, **options):
        assert not requete.has_proxy()
        if requete.type == "https":
            contexte = options["context"]
            assert contexte.verify_mode == ssl.CERT_REQUIRED and contexte.check_hostname
        trace.appels.append((requete.get_method(), requete.full_url))
        if trace.erreur:
            raise trace.erreur
        entetes = Message()
        entetes["Location"] = "https://interdit.example.test/"
        contenu = {"message": "API running.", "data": {"version": "fictive"}, "prive": "corps-fictif"}
        reponse = addinfourl(io.BytesIO(json.dumps(contenu).encode()), entetes, requete.full_url, trace.statut)
        reponse.msg = "detail-fictif"
        return reponse

    monkeypatch.setattr(urllib.request.AbstractHTTPHandler, "do_open", ouvrir)
    return trace


def executer(script):
    with patch.object(sys.stdout, "isatty", return_value=True), pytest.raises(SystemExit) as sortie:
        runpy.run_path(str(DOSSIER / (script + ".py")), run_name="__main__")
    return sortie.value.code


@pytest.mark.parametrize("refus", ["compte", "terminal", "confirmation", "uid"])
def test_refus_avant_lecture(simulation, monkeypatch, refus):
    module = simulation.commun
    monkeypatch.setattr(module, "charger", lambda _: pytest.fail("Lecture interdite"))
    if refus == "compte":
        monkeypatch.setattr(module.pwd, "getpwuid", lambda _: SimpleNamespace(pw_name="labpilot-dev"))
    elif refus == "terminal":
        monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    elif refus == "uid":
        monkeypatch.setattr(module.os, "geteuid", lambda: -1)
    else:
        monkeypatch.setattr("builtins.input", lambda _: "NON")
    for nom in ("configuration", "home_assistant", "proxmox"):
        assert executer(nom) == 1
    assert not simulation.appels


@pytest.mark.parametrize("defaut", ["absent", "mode", "lien", "proprietaire", "token", "doublon",
                                    "url", "identifiant", "ca", "tls_log", "interpolation"])
def test_configuration_refusee(simulation, monkeypatch, defaut, capsys):
    fichier = simulation.fichier
    if defaut == "absent":
        fichier.unlink()
    elif defaut == "mode":
        fichier.chmod(0o640)
    elif defaut == "lien":
        fichier.symlink_to(fichier.rename(fichier.with_name("fictif")))
    elif defaut == "proprietaire":
        monkeypatch.setattr(simulation.commun.os, "getuid", lambda: -1)
        monkeypatch.setattr(simulation.commun.os, "geteuid", lambda: -1)
    elif defaut == "ca":
        monkeypatch.setattr(simulation.commun.os.path, "isfile", lambda chemin: False)
    elif defaut == "tls_log":
        monkeypatch.setenv("SSLKEYLOGFILE", "interdit")
    else:
        fichier.write_text({
            "token": CONFIG.replace("fictif-ha", ""),
            "doublon": CONFIG + "HOME_ASSISTANT_TOKEN=fictif-ha",
            "url": CONFIG.replace("https://pve", "http://pve"),
            "identifiant": CONFIG.replace("test@pve!lecture", "test"),
            "interpolation": CONFIG.replace("fictif-ha", "${SECRET}"),
        }[defaut])
    assert executer("configuration") == 2
    assert not simulation.appels and capsys.readouterr().out == "Configuration invalide.\n"


def test_configuration_locale(simulation):
    simulation.fichier.chmod(0o400)
    assert executer("configuration") == 0
    assert not simulation.appels


@pytest.mark.parametrize("script,url", [
    ("home_assistant", "https://ha.example.test/api/"),
    ("proxmox", "https://pve.example.test:8006/api2/json/version"),
])
@pytest.mark.parametrize("statut,code", [(200, 0), (302, 6), (401, 3), (403, 4), (500, 6)])
def test_get_unique_et_sortie_fermee(simulation, script, url, statut, code, capsys):
    simulation.statut = statut
    assert executer(script) == code
    assert simulation.appels == [("GET", url)]
    sortie = capsys.readouterr()
    assert sortie.out == simulation.commun.MESSAGES[code] + "\n" and not sortie.err


@pytest.mark.parametrize("script", ["home_assistant", "proxmox"])
@pytest.mark.parametrize("erreur,code", [
    (ssl.SSLError("detail-fictif"), 5),
    (urllib.error.URLError(ssl.SSLCertVerificationError("detail-fictif")), 5),
    (urllib.error.URLError(ConnectionError("detail-fictif")), 6),
])
def test_erreur_sans_fuite(simulation, script, erreur, code, capsys):
    simulation.erreur = erreur
    assert executer(script) == code
    assert len(simulation.appels) == 1
    assert "fictif" not in str(capsys.readouterr())


@pytest.mark.parametrize("accord,code", [("NON", 1), ("HTTP", 0)])
def test_http_explicite(simulation, monkeypatch, accord, code, capsys):
    simulation.fichier.write_text(CONFIG.replace("https://ha", "http://ha"))
    entrees = iter(["OUI", accord])
    monkeypatch.setattr("builtins.input", lambda _: next(entrees))
    assert executer("home_assistant") == code
    assert "sans chiffrement" in capsys.readouterr().out
    assert simulation.appels == ([] if code else [("GET", "http://ha.example.test/api/")])
