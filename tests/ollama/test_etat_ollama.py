import io
import json
import subprocess
import sys
import traceback
from pathlib import Path

import pytest

from labpilot.ollama import ollama, ollama_securite as securite
from labpilot.ollama.ollama_resolution import _EchecResolution
from labpilot.agent.tools import etat_ollama


IPV4 = "http://127.0.0.1:11434"
IPV6 = "http://[::1]:11434"
DNS = "https://ollama.example.test:443"
FICTIF = "confidentiel-fictif"
REPONSES = [
    {"version": "0.0.1"},
    {"models": [{"name": "modele-fictif:2"}, {"name": "modele-fictif:1"}]},
    {"models": [{"name": "modele-fictif:1"}]},
]


def configurer(monkeypatch, url, politique):
    monkeypatch.setattr(ollama, "OLLAMA_URL", url)
    monkeypatch.setattr(ollama, "OLLAMA_ALLOWED_ENDPOINTS", politique)


def verifier_erreur(erreur, code):
    assert erreur.code == code
    assert erreur.__context__ is erreur.__cause__ is None
    assert FICTIF not in str(erreur)
    assert FICTIF not in "".join(traceback.format_exception(erreur))


def simuler_transport(patch, reponses, *, pair_inattendu=None, san_invalide=None):
    """Simuler les sockets tout en faisant exécuter HTTPConnection et le transport."""
    traces = []
    destinations = []
    requetes = []
    sockets = []
    attendus = iter(reponses)

    class Socket:
        def __init__(self, famille, type_socket):
            assert type_socket == securite.socket.SOCK_STREAM
            self.famille = famille
            self.fermee = False
            self.delai = None
            self.index = len(sockets)
            sockets.append(self)
            self.reponse = next(attendus)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.close()

        def settimeout(self, delai):
            self.delai = delai

        def connect(self, destination):
            traces.append((self.index, "connexion"))
            self.destination = destination
            destinations.append(destination)
            if isinstance(self.reponse, OSError):
                raise self.reponse

        def getpeername(self):
            traces.append((self.index, "pair"))
            if self.index == pair_inattendu:
                return (self.destination[0], self.destination[1] + 1, *self.destination[2:])
            return self.destination

        def getpeercert(self):
            traces.append((self.index, "san"))
            nom = f"{FICTIF}.example.test" if self.index == san_invalide else "Ollama.Example.Test"
            return {"subjectAltName": (("DNS", nom),)}

        def sendall(self, octets):
            traces.append((self.index, "http"))
            requetes.append(octets)

        def makefile(self, mode):
            assert mode == "rb"
            statut, corps = self.reponse if isinstance(self.reponse, tuple) else (200, self.reponse)
            if not isinstance(corps, bytes):
                corps = json.dumps(corps).encode()
            entetes = (
                f"HTTP/1.1 {statut} Fictif\r\nContent-Length: {len(corps)}\r\n"
                f"Location: http://{FICTIF}.example.test:80\r\n\r\n"
            ).encode()
            return io.BytesIO(entetes + corps)

        def close(self):
            self.fermee = True

    class TLS:
        def __init__(self, protocole):
            assert protocole == securite.ssl.PROTOCOL_TLS_CLIENT

        def load_default_certs(self):
            assert self.hostname_checks_common_name is False

        def wrap_socket(self, sock, *, server_hostname):
            traces.append((sock.index, "tls", server_hostname))
            return sock

    patch.setattr(securite.socket, "socket", Socket)
    patch.setattr(securite.ssl, "SSLContext", TLS)
    patch.setattr(securite.socket, "getaddrinfo", lambda *_: pytest.fail("Seconde résolution interdite"))
    patch.setenv("HTTP_PROXY", "http://proxy.example.test:8080")
    patch.setenv("HTTPS_PROXY", "http://proxy.example.test:8080")
    return traces, destinations, requetes, sockets


@pytest.mark.parametrize(("url", "liste", "code"), [
    (None, None, "ollama_configuration_absente"),
    (DNS, None, "ollama_politique_absente"),
    (DNS, DNS + ",", "ollama_politique_invalide"),
    (f"http://{FICTIF}@ollama.example.test:80", DNS, "ollama_configuration_invalide"),
    ("http://192.0.2.1:11434", DNS, "ollama_destination_non_admissible"),
    (DNS, IPV4, "ollama_destination_non_approuvee"),
])
def test_refus_configuration_avant_resolution_ou_connexion(monkeypatch, url, liste, code):
    configurer(monkeypatch, url, liste)
    monkeypatch.setattr(securite, "_resoudre_systeme", lambda *_: pytest.fail("DNS inattendu"))
    monkeypatch.setattr(securite.socket, "socket", lambda *_: pytest.fail("Connexion inattendue"))
    with pytest.raises(securite.ErreurOllama) as capture:
        etat_ollama()
    verifier_erreur(capture.value, code)


@pytest.mark.parametrize(("url", "destination", "famille"), [
    (IPV4, ("127.0.0.1", 11434), securite.socket.AF_INET),
    (IPV6, ("::1", 11434, 0, 0), securite.socket.AF_INET6),
])
def test_ip_litterale_get_et_resultat_historique(monkeypatch, url, destination, famille):
    configurer(monkeypatch, url, url)
    monkeypatch.setattr(securite, "_resoudre_systeme", lambda *_: pytest.fail("DNS inattendu"))
    traces, destinations, requetes, sockets = simuler_transport(monkeypatch, REPONSES)
    assert etat_ollama() == {
        "disponible": True, "version": "0.0.1",
        "modeles": ["modele-fictif:2", "modele-fictif:1"],
        "modeles_actifs": ["modele-fictif:1"],
    }
    assert destinations == [destination] * 3
    assert [requete.split(b"\r\n")[0] for requete in requetes] == [
        b"GET /api/version HTTP/1.1", b"GET /api/tags HTTP/1.1", b"GET /api/ps HTTP/1.1",
    ]
    host = url.split("://")[1].encode()
    assert all(b"\r\nHost: " + host + b"\r\n" in requete for requete in requetes)
    assert len({id(socket) for socket in sockets}) == 3
    assert all(socket.delai == 5 and socket.fermee and socket.famille == famille for socket in sockets)
    assert traces == [(i, etape) for i in range(3) for etape in ("connexion", "pair", "http")]


def test_dns_https_un_plan_par_invocation(monkeypatch):
    configurer(monkeypatch, DNS, DNS)
    appels = []
    adresses = iter(("10.0.0.2", "10.0.0.3"))

    def resoudre(nom):
        appels.append(nom)
        return [[6, "fc00::1", 0], [4, "10.0.0.20", 0], [4, next(adresses), 0]]

    monkeypatch.setattr(securite, "_resoudre_systeme", resoudre)
    traces, destinations, requetes, sockets = simuler_transport(monkeypatch, REPONSES * 2)
    assert etat_ollama()["version"] == "0.0.1"
    assert etat_ollama()["version"] == "0.0.1"
    assert appels == ["ollama.example.test."] * 2
    assert destinations == [("10.0.0.2", 443)] * 3 + [("10.0.0.3", 443)] * 3
    assert all(b"\r\nHost: ollama.example.test:443\r\n" in requete for requete in requetes)
    assert traces == [
        trace
        for i in range(6)
        for trace in [(i, "connexion"), (i, "pair"), (i, "tls", "ollama.example.test"), (i, "san"), (i, "http")]
    ]
    assert len(sockets) == 6 and all(socket.delai == 5 and socket.fermee for socket in sockets)


@pytest.mark.parametrize(("reponse", "erreur", "code"), [
    ([[4, "10.0.0.1", 0], [4, "192.0.2.1", 0]], None, "ollama_resolution_interdite"),
    ([[6, "fc00::1%2", 0]], None, "ollama_resolution_invalide"),
    ([[6, "fc00::1", 2]], None, "ollama_resolution_invalide"),
    (None, "ollama_resolution_echouee", "ollama_resolution_echouee"),
    (None, "ollama_resolution_delai_depasse", "ollama_resolution_delai_depasse"),
])
def test_resolution_refusee_avant_connexion(monkeypatch, reponse, erreur, code):
    configurer(monkeypatch, DNS, DNS)

    def resoudre(nom):
        assert nom == "ollama.example.test."
        if erreur:
            raise _EchecResolution(erreur)
        return reponse

    monkeypatch.setattr(securite, "_resoudre_systeme", resoudre)
    monkeypatch.setattr(securite.socket, "socket", lambda *_: pytest.fail("Connexion inattendue"))
    with pytest.raises(securite.ErreurOllama) as capture:
        etat_ollama()
    verifier_erreur(capture.value, code)


@pytest.mark.parametrize(("options", "code"), [
    ({"pair_inattendu": 1}, "ollama_pair_inattendu"),
    ({"san_invalide": 1}, "ollama_tls"),
])
def test_pair_et_tls_verifies_sur_chaque_get(monkeypatch, options, code):
    configurer(monkeypatch, DNS, DNS)
    monkeypatch.setattr(securite, "_resoudre_systeme", lambda *_: [[4, "10.0.0.2", 0], [4, "10.0.0.1", 0]])
    traces, destinations, requetes, sockets = simuler_transport(monkeypatch, REPONSES, **options)
    with pytest.raises(securite.ErreurOllama) as capture:
        etat_ollama()
    verifier_erreur(capture.value, code)
    assert destinations == [("10.0.0.1", 443)] * 2
    assert len(requetes) == 1
    assert (1, "http") not in traces
    if code == "ollama_pair_inattendu":
        assert (1, "tls", "ollama.example.test") not in traces
    assert all(socket.fermee for socket in sockets)


@pytest.mark.parametrize(("index", "reponse", "code"), [
    (0, (200, FICTIF.encode()), "ollama_reponse_invalide"),
    (0, {"version": {FICTIF: "fictif"}}, "ollama_reponse_invalide"),
    (0, TimeoutError(FICTIF), "ollama_delai_depasse"),
    (1, (302, FICTIF.encode()), "ollama_redirection_refusee"),
    (1, (403, FICTIF.encode()), "ollama_http"),
    (1, {"models": None}, "ollama_reponse_invalide"),
    (1, {"models": [{FICTIF: "fictif"}]}, "ollama_reponse_invalide"),
    (2, {"models": [{"name": 1}]}, "ollama_reponse_invalide"),
    (2, [], "ollama_reponse_invalide"),
])
def test_arret_sur_erreur_assainie(monkeypatch, index, reponse, code):
    configurer(monkeypatch, IPV4, IPV4)
    reponses = REPONSES.copy()
    reponses[index] = reponse
    _, destinations, _, sockets = simuler_transport(monkeypatch, reponses)
    try:
        raise RuntimeError(FICTIF)
    except RuntimeError as appelant:
        with pytest.raises(securite.ErreurOllama) as capture:
            etat_ollama()
        verifier_erreur(capture.value, code)
        assert sys.exception() is appelant
        assert appelant.__context__ is appelant.__cause__ is None
    assert len(destinations) == index + 1
    assert all(socket.fermee for socket in sockets)


def test_aucun_modele_reellement_installe_ou_charge(monkeypatch):
    configurer(monkeypatch, IPV4, IPV4)
    simuler_transport(monkeypatch, [{"version": "0.0.1"}, {"models": []}, {"models": []}])
    assert etat_ollama() == {"disponible": True, "version": "0.0.1", "modeles": [], "modeles_actifs": []}


@pytest.mark.parametrize("config_valide", [False, True])
def test_pont_persistant_simule(config_valide):
    programme = """
import sys
from _pytest.monkeypatch import MonkeyPatch
from test_etat_ollama import IPV4, REPONSES, configurer, simuler_transport
from labpilot.bridge import bridge

with MonkeyPatch.context() as patch:
    url = IPV4 if sys.argv[1] == "valide" else None
    configurer(patch, url, url)
    simuler_transport(patch, REPONSES + [(503, b"confidentiel-fictif")])
    bridge.main()
"""
    requetes = [{"name": "etat_ollama"}, {"name": "etat_ollama"}, {"name": "heure_actuelle"}]
    processus = subprocess.run(
        [sys.executable, "-c", programme, "valide" if config_valide else "absente"],
        input="".join(json.dumps(requete) + "\n" for requete in requetes),
        cwd=Path(__file__).resolve().parents[2],
        env={"PYTHONPATH": "tests/ollama", "PYTHONDONTWRITEBYTECODE": "1", "PYTHON_DOTENV_DISABLED": "1"},
        text=True, capture_output=True, timeout=5, check=True,
    )
    assert processus.stderr == ""
    assert FICTIF not in processus.stdout
    premier, erreur, suivant = map(json.loads, processus.stdout.splitlines())
    if config_valide:
        assert premier == {"success": True, "result": {
            "disponible": True, "version": "0.0.1",
            "modeles": ["modele-fictif:2", "modele-fictif:1"], "modeles_actifs": ["modele-fictif:1"],
        }}
    else:
        assert premier == erreur
    assert erreur == {"success": False, "error": {
        "type": "ErreurOllama",
        "message": "Ollama a retourné une erreur HTTP." if config_valide else "L’origine Ollama est absente.",
    }}
    assert suivant["success"] is True and isinstance(suivant["result"], str)
