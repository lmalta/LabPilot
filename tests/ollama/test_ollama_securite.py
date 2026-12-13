import io
import json
import runpy
import subprocess
import sys
import traceback
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from labpilot.ollama import ollama
from labpilot.ollama import ollama_resolution as resolution
from labpilot.ollama import ollama_securite as securite


CORPUS = json.loads((Path(__file__).parents[1] / "fixtures/ollama_destinations.json").read_text())
DNS = "https://ollama.example.test:443"
IP = "http://[::1]:11434"
MARQUEUR = "information-confidentielle-fictive"


@pytest.mark.parametrize("cas", CORPUS["configuration"], ids=lambda cas: cas["id"])
def test_configuration(cas, monkeypatch):
    def interdit(*args, **kwargs):
        pytest.fail("La validation de la configuration doit être pure")

    monkeypatch.setattr(securite, "_resoudre_systeme", interdit)
    monkeypatch.setattr(securite.socket, "socket", interdit)
    args = cas["ollama_url"], cas["ollama_allowed_endpoints"]
    if cas["decision"] == "acceptee":
        assert securite.autoriser_origine(*args).origine.canonique == cas["origine_canonique"]
    else:
        with pytest.raises(securite.ErreurOllama) as capture:
            securite.autoriser_origine(*args)
        assert capture.value.code == cas["code"]
        assert capture.value.__context__ is capture.value.__cause__ is None


@pytest.mark.parametrize("cas", CORPUS["resolution"], ids=lambda cas: cas["id"])
def test_resolution_simulee(cas, monkeypatch):
    appels = []

    def resoudre(nom):
        appels.append(nom)
        if "erreur_simulee" in cas:
            raise resolution._EchecResolution(cas["erreur_simulee"])
        return cas["adresses"]

    monkeypatch.setattr(securite, "_resoudre_systeme", resoudre)
    monkeypatch.setattr(securite.socket, "socket", lambda *args: pytest.fail("Socket ouverte"))
    origine = securite.autoriser_origine(cas["origine"], cas["origine"])
    if cas["decision"] == "acceptee":
        plan = securite.preparer_connexion(origine)
        assert plan.adresse == cas["adresse_selectionnee"]
        famille = securite.socket.AF_INET6 if ":" in plan.adresse else securite.socket.AF_INET
        assert plan.famille == famille
    else:
        with pytest.raises(securite.ErreurOllama) as capture:
            securite.preparer_connexion(origine)
        assert capture.value.code == cas["code"]
    assert appels == ["ollama.example.test."]


def test_origine_et_plan_immuables_et_non_interchangeables(monkeypatch):
    def interdit(*args):
        pytest.fail("Résolution ou connexion inattendue")

    monkeypatch.setattr(securite, "_resoudre_systeme", interdit)
    monkeypatch.setattr(securite.socket, "socket", interdit)
    origine = securite.autoriser_origine(IP, IP)
    plan = securite.preparer_connexion(origine)
    with pytest.raises(FrozenInstanceError):
        origine.origine.port = 80
    with pytest.raises(FrozenInstanceError):
        plan.adresse = "::2"
    autre = securite.autoriser_origine(IP, IP)
    for action in (
        lambda: securite.OrigineApprouvee(origine.origine),
        lambda: securite.PlanConnexion(origine, "::1", plan.famille),
        lambda: securite.preparer_connexion(origine.origine),
        lambda: securite.preparer_connexion(object.__new__(securite.OrigineApprouvee)),
        lambda: securite._echanger(autre, plan, "chat"),
        lambda: securite._echanger(origine, {}, "chat"),
        lambda: securite._echanger(origine, object.__new__(securite.PlanConnexion), "chat"),
    ):
        with pytest.raises(securite.ErreurOllama, match="approuvée"):
            action()
    with pytest.raises(securite.ErreurOllama, match="invalide"):
        securite._echanger(origine, plan, "/api/fictive")


class SocketSimulee:
    def __init__(self, trace, reponse, *, pair=None, erreur=None):
        self.trace = trace
        self.reponse = reponse
        self.pair = pair
        self.erreur = erreur
        self.destination = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def connect(self, destination):
        self.trace.append(("connect", destination))
        self.destination = destination
        if self.erreur:
            raise self.erreur

    def getpeername(self):
        self.trace.append(("pair",))
        return self.pair or self.destination

    def sendall(self, octets):
        self.trace.append(("http", octets))

    def makefile(self, mode):
        assert mode == "rb"
        return io.BytesIO(self.reponse)

    def close(self):
        self.trace.append(("fermeture",))


@pytest.fixture
def transport(monkeypatch):
    trace = []

    def installer(*, statut=200, corps=b'{"message":{"content":"exemple"}}', san=(), pair=None,
                  erreur_tcp=None, erreur_tls=None):
        brut = (f"HTTP/1.1 {statut} Fictif\r\nContent-Length: {len(corps)}\r\n"
                f"Location: http://{MARQUEUR}.example.test:80\r\n\r\n").encode() + corps

        def socket(famille, type_socket):
            trace.append(("socket", famille, type_socket))
            return SocketSimulee(trace, brut, pair=pair, erreur=erreur_tcp)

        class ContexteTLS:
            hostname_checks_common_name = True

            def __init__(self, protocole):
                assert protocole == securite.ssl.PROTOCOL_TLS_CLIENT

            def load_default_certs(self):
                assert self.hostname_checks_common_name is False
                trace.append(("confiance",))

            def wrap_socket(self, sock, *, server_hostname):
                trace.append(("tls", server_hostname))
                if erreur_tls:
                    raise erreur_tls

                def certificat():
                    trace.append(("san",))
                    return {"subjectAltName": san, "subject": ((("commonName", server_hostname),),)}

                sock.getpeercert = certificat
                return sock

        def resolution_implicite(*args, **kwargs):
            pytest.fail("Seconde résolution interdite")

        monkeypatch.setattr(securite.socket, "socket", socket)
        monkeypatch.setattr(securite.socket, "getaddrinfo", resolution_implicite)
        monkeypatch.setattr(securite.ssl, "SSLContext", ContexteTLS)
        monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.test:8080")
        monkeypatch.setenv("HTTP_PROXY", "http://proxy.example.test:8080")
        return trace

    return installer


def _configurer(monkeypatch, url, politique):
    monkeypatch.setattr(ollama, "OLLAMA_URL", url)
    monkeypatch.setattr(ollama, "OLLAMA_ALLOWED_ENDPOINTS", politique)


def _verifier_erreur(capture, code):
    erreur = capture.value
    assert erreur.code == code
    assert erreur.__context__ is erreur.__cause__ is None
    assert MARQUEUR not in str(erreur)
    assert MARQUEUR not in "".join(traceback.format_exception(erreur))


def test_client_dns_resout_chaque_appel_et_conserve_la_requete(monkeypatch, transport):
    trace = transport(san=(("DNS", "Ollama.Example.Test"),))
    _configurer(monkeypatch, DNS, DNS)
    appels = []
    adresses = iter(("10.0.0.1", "10.0.0.2"))

    def resoudre(nom):
        appels.append(nom)
        return [[6, "fc00::1", 0], [4, next(adresses), 0]]

    monkeypatch.setattr(securite, "_resoudre_systeme", resoudre)
    messages = [{"role": "user", "content": "question fictive"}]
    for _ in range(2):
        assert ollama.interroger_ollama(messages) == {"content": "exemple"}
    assert appels == ["ollama.example.test."] * 2
    assert [t[1] for t in trace if t[0] == "connect"] == [("10.0.0.1", 443), ("10.0.0.2", 443)]
    assert [t[0] for t in trace[:8]] == ["socket", "connect", "pair", "confiance", "tls", "san", "http", "http"]
    assert [t for t in trace if t[0] == "tls"] == [("tls", "ollama.example.test")] * 2
    entetes, corps = [t[1] for t in trace if t[0] == "http"][:2]
    assert entetes.startswith(b"POST /api/chat HTTP/1.1\r\n")
    assert b"\r\nHost: ollama.example.test:443\r\n" in entetes
    assert json.loads(corps) == {
        "model": ollama.OLLAMA_MODEL, "messages": messages, "tools": ollama.DEFINITIONS_OUTILS,
        "stream": False, "think": False,
    }
    assert trace[-1] == ("fermeture",)


def test_client_ipv6_host_et_identite_ip(monkeypatch, transport):
    trace = transport(san=(("IP Address", "0:0:0:0:0:0:0:1"),))
    url = IP.replace("http:", "https:")
    _configurer(monkeypatch, url, url)
    monkeypatch.setattr(securite, "_resoudre_systeme", lambda *_: pytest.fail("DNS inattendu"))
    ollama.interroger_ollama([])
    assert trace[0][1] == securite.socket.AF_INET6
    assert trace[1] == ("connect", ("::1", 11434, 0, 0))
    assert trace[4] == ("tls", "::1")
    assert b"\r\nHost: [::1]:11434\r\n" in trace[6][1]


@pytest.mark.parametrize("san", [(), (("DNS", "*.example.test"),), (("DNS", "autre.example.test"),),
                                 (("IP Address", "10.0.0.1"),)])
def test_tls_dns_refuse_identite_non_exacte(monkeypatch, transport, san):
    trace = transport(san=san)
    _configurer(monkeypatch, DNS, DNS)
    monkeypatch.setattr(securite, "_resoudre_systeme", lambda *_: [[4, "10.0.0.1", 0]])
    with pytest.raises(securite.ErreurOllama) as capture:
        ollama.interroger_ollama([])
    _verifier_erreur(capture, "ollama_tls")
    assert [t[0] for t in trace[:6]] == ["socket", "connect", "pair", "confiance", "tls", "san"]
    assert {t[0] for t in trace[6:]} == {"fermeture"}


@pytest.mark.parametrize(("options", "code", "https"), [
    ({"pair": ("127.0.0.2", 11434)}, "ollama_pair_inattendu", True),
    ({"pair": ("127.0.0.1", 8080)}, "ollama_pair_inattendu", True),
    ({"erreur_tls": securite.ssl.SSLCertVerificationError(MARQUEUR)}, "ollama_tls", True),
    ({"san": (("IP Address", "127.0.0.2"),)}, "ollama_tls", True),
    ({"erreur_tcp": TimeoutError(MARQUEUR)}, "ollama_delai_depasse", False),
    ({"erreur_tcp": OSError(MARQUEUR)}, "ollama_connexion", False),
])
def test_echecs_avant_emission_http(monkeypatch, transport, options, code, https):
    trace = transport(**options)
    url = f"{'https' if https else 'http'}://127.0.0.1:11434"
    _configurer(monkeypatch, url, url)
    try:
        raise RuntimeError(MARQUEUR)
    except RuntimeError as appelant:
        with pytest.raises(securite.ErreurOllama) as capture:
            ollama.interroger_ollama([])
        _verifier_erreur(capture, code)
        assert sys.exception() is appelant
        assert appelant.__context__ is appelant.__cause__ is None
    assert sum(t[0] == "connect" for t in trace) == 1
    assert all(t[0] != "http" for t in trace)
    assert trace[-1] == ("fermeture",)
    if code == "ollama_pair_inattendu":
        assert [t[0] for t in trace] == ["socket", "connect", "pair", "fermeture"]


@pytest.mark.parametrize(("statut", "corps", "code"), [
    *((statut, MARQUEUR.encode(), "ollama_redirection_refusee") for statut in (300, 301, 302, 303, 304, 307, 308, 399)),
    (403, MARQUEUR.encode(), "ollama_http"),
    (200, MARQUEUR.encode(), "ollama_reponse_invalide"),
    (200, b'{"message":{"valeur":NaN}}', "ollama_reponse_invalide"),
    (200, b'{"message":{"valeur":1e999}}', "ollama_reponse_invalide"),
    (200, b'{"message":"invalide"}', "ollama_reponse_invalide"),
])
def test_reponses_assainies_sans_reconnexion(monkeypatch, transport, statut, corps, code):
    trace = transport(statut=statut, corps=corps)
    _configurer(monkeypatch, IP, IP)
    with pytest.raises(securite.ErreurOllama) as capture:
        ollama.interroger_ollama([])
    _verifier_erreur(capture, code)
    assert sum(t[0] == "socket" for t in trace) == 1
    assert sum(t[0] == "connect" for t in trace) == 1
    assert trace[-1] == ("fermeture",)


def test_transport_sans_repli_et_delai_conversationnel_inchange(monkeypatch, transport):
    trace = transport()
    _configurer(monkeypatch, IP, IP)
    assert ollama.interroger_ollama([]) == {"content": "exemple"}
    assert trace[-1] == ("fermeture",)
    # La socket simulée ne propose pas settimeout. Le client conserve le délai système.
    connexion = securite._ConnexionSansRepli("ollama.example.test", 80)
    with pytest.raises(securite.ErreurOllama) as capture:
        connexion.request("GET", "/api/version")
    assert capture.value.code == "ollama_connexion"
    assert sum(t[0] == "socket" for t in trace) == 1


@pytest.mark.parametrize(("url", "liste", "code"), [
    (DNS, IP, "ollama_destination_non_approuvee"),
    (DNS, DNS, "ollama_resolution_interdite"),
])
def test_origine_ou_resolution_refusee_sans_socket(monkeypatch, url, liste, code):
    appels = []

    def resoudre(nom):
        appels.append(nom)
        return [[4, "10.0.0.1", 0], [4, "192.0.2.1", 0]]

    _configurer(monkeypatch, url, liste)
    monkeypatch.setattr(securite, "_resoudre_systeme", resoudre)
    monkeypatch.setattr(securite.socket, "socket", lambda *_: pytest.fail("Socket ouverte"))
    with pytest.raises(securite.ErreurOllama) as capture:
        ollama.interroger_ollama([])
    _verifier_erreur(capture, code)
    assert appels == (["ollama.example.test."] if url == liste else [])


def test_pas_de_seconde_adresse_apres_echec(monkeypatch, transport):
    trace = transport(erreur_tcp=ConnectionRefusedError(MARQUEUR))
    _configurer(monkeypatch, DNS, DNS)
    monkeypatch.setattr(securite, "_resoudre_systeme", lambda *_: [[4, "10.0.0.2", 0], [4, "10.0.0.1", 0]])
    with pytest.raises(securite.ErreurOllama) as capture:
        ollama.interroger_ollama([])
    _verifier_erreur(capture, "ollama_connexion")
    assert [t for t in trace if t[0] == "connect"] == [("connect", ("10.0.0.1", 443))]


def _programme(monkeypatch, code):
    monkeypatch.setattr(resolution, "_COMMANDE", (sys.executable, "-I", "-S", "-c", code))


@pytest.mark.parametrize(("programme", "code"), [
    ("raise SystemExit(2)", "ollama_resolution_echouee"),
    ("raise SystemExit(3)", "ollama_resolution_invalide"),
    ("pass", "ollama_resolution_invalide"),
    ("print('[[')", "ollama_resolution_invalide"),
    ("print('[]', end='')", "ollama_resolution_invalide"),
    ("print('[]\\n[]')", "ollama_resolution_invalide"),
    ("print('x' * 8193)", "ollama_resolution_invalide"),
    ("print('[' + ','.join(['[4, \"10.0.0.1\", 0]'] * 65) + ']')", "ollama_resolution_invalide"),
    ("import time; print('[[4, \"10.0.0.1\", 0]]', flush=True); time.sleep(20)", "ollama_resolution_delai_depasse"),
    ("import os, time; os.close(1); time.sleep(20)", "ollama_resolution_delai_depasse"),
])
def test_resolution_processus_simule(monkeypatch, programme, code):
    _programme(monkeypatch, programme)
    monkeypatch.setattr(resolution, "_BUDGET", 0.25 if "sleep" in programme else 3.0)
    processus = []
    ouvrir = subprocess.Popen

    def lancer(args, **options):
        assert args[-2:] == ("ollama.example.test.", "64")
        assert options["env"] == {}
        assert options["shell"] is False
        assert options["stdin"] == options["stderr"] == subprocess.DEVNULL
        enfant = ouvrir(args, **options)
        processus.append(enfant)
        return enfant

    monkeypatch.setattr(resolution.subprocess, "Popen", lancer)
    monkeypatch.setattr(securite.socket, "socket", lambda *_: pytest.fail("Socket ouverte"))
    _configurer(monkeypatch, DNS, DNS)
    with pytest.raises(securite.ErreurOllama) as capture:
        ollama.interroger_ollama([])
    _verifier_erreur(capture, code)
    assert len(processus) == 1
    assert processus[0].returncode is not None
    assert processus[0].stdout.closed
    _programme(monkeypatch, 'print(\'[[4,"10.0.0.1",0]]\')')
    monkeypatch.setattr(resolution, "_BUDGET", 3.0)
    assert resolution._resoudre_systeme("ollama.example.test.") == [[4, "10.0.0.1", 0]]


def test_creation_resolution_echouee(monkeypatch):
    def echec(*args, **kwargs):
        raise OSError(MARQUEUR)

    monkeypatch.setattr(resolution.subprocess, "Popen", echec)
    origine = securite.autoriser_origine(DNS, DNS)
    with pytest.raises(securite.ErreurOllama) as capture:
        securite.preparer_connexion(origine)
    _verifier_erreur(capture, "ollama_resolution_echouee")


def test_interruption_recupere_enfant_sans_connexion(monkeypatch):
    _programme(monkeypatch, "import time; time.sleep(20)")
    processus = []

    def interrompre(enfant, echeance):
        processus.append(enfant)
        raise KeyboardInterrupt

    monkeypatch.setattr(resolution, "_lire_reponse", interrompre)
    monkeypatch.setattr(securite.socket, "socket", lambda *_: pytest.fail("Socket ouverte"))
    _configurer(monkeypatch, DNS, DNS)
    with pytest.raises(KeyboardInterrupt):
        ollama.interroger_ollama([])
    assert processus[0].returncode is not None
    assert processus[0].stdout.closed


def test_residuel_bloque_nouveaux_enfants_jusqua_recuperation(monkeypatch):
    class Enfant:
        stdout = io.BytesIO()
        termine = False

        def poll(self):
            return 0 if self.termine else None

        def kill(self):
            pass

        def wait(self, timeout=None):
            if timeout is not None:
                raise subprocess.TimeoutExpired("résolveur simulé", timeout)
            self.termine = True

    enfant = Enfant()
    recuperations = []
    ouvertures = []

    def ouvrir(*args, **kwargs):
        ouvertures.append(args)
        return enfant

    def lire(*args):
        raise resolution._EchecResolution("ollama_resolution_delai_depasse")

    class Fil:
        def __init__(self, *, target, daemon):
            assert daemon
            self.target = target

        def start(self):
            recuperations.append(self.target)

    monkeypatch.setattr(resolution, "_RESIDUEL", None)
    monkeypatch.setattr(resolution.subprocess, "Popen", ouvrir)
    monkeypatch.setattr(resolution, "_lire_reponse", lire)
    monkeypatch.setattr(resolution, "Thread", Fil)
    with pytest.raises(resolution._EchecResolution, match="delai_depasse"):
        resolution._resoudre_systeme("ollama.example.test.")
    assert enfant.stdout.closed
    for _ in range(2):
        with pytest.raises(resolution._EchecResolution, match="echouee"):
            resolution._resoudre_systeme("ollama.example.test.")
    assert len(ouvertures) == len(recuperations) == 1
    recuperations[0]()
    monkeypatch.setattr(resolution, "_lire_reponse", lambda *_: [[4, "10.0.0.1", 0]])
    assert resolution._resoudre_systeme("ollama.example.test.") == [[4, "10.0.0.1", 0]]
    assert len(ouvertures) == 2
    assert resolution._RESIDUEL is None


@pytest.mark.parametrize(("url", "liste", "code"), [
    (None, None, "ollama_configuration_absente"),
    ("invalide", DNS, "ollama_configuration_invalide"),
    (DNS, IP, "ollama_destination_non_approuvee"),
])
def test_demarrage_autonome_et_pont_independant(monkeypatch, capsys, url, liste, code):
    from labpilot.agent import agent
    from labpilot.bridge import bridge

    _configurer(monkeypatch, url, liste)
    monkeypatch.setattr(agent, "Agent", lambda: pytest.fail("Agent démarré"))
    with pytest.raises(SystemExit) as capture:
        runpy.run_path(str(Path(__file__).resolve().parents[2] / "labpilot.py"), run_name="__main__")
    assert capture.value.code == 1
    assert capsys.readouterr().err.startswith(code + " — ")
    assert bridge.traiter_requete({"name": "heure_actuelle"})["success"] is True


def test_programme_enfant_utilise_getaddrinfo_tcp_sans_environnement_herite(monkeypatch):
    # Le programme de production s'exécute dans un véritable enfant. Seule
    # la fonction getaddrinfo y est substituée avant l'exécution du programme.
    prelude = """
import os
import socket

assert "LABPILOT_MARQUEUR_TEST" not in os.environ

def getaddrinfo(nom, port, famille, type_socket, protocole):
    assert (nom, port, famille, type_socket, protocole) == (
        "ollama.example.test.", None, socket.AF_UNSPEC, socket.SOCK_STREAM, socket.IPPROTO_TCP
    )
    return [
        (socket.AF_INET6, type_socket, protocole, "", ("fc00::1", 0, 0, 0)),
        (socket.AF_INET, type_socket, protocole, "", ("10.0.0.1", 0)),
    ]

socket.getaddrinfo = getaddrinfo
"""
    monkeypatch.setenv("LABPILOT_MARQUEUR_TEST", MARQUEUR)
    _programme(monkeypatch, prelude + resolution._PROGRAMME)
    origine = securite.autoriser_origine(DNS, DNS)
    assert securite.preparer_connexion(origine).adresse == "10.0.0.1"


def test_resolution_concurrente_refusee_sans_nouvel_enfant(monkeypatch):
    def interdit(*args, **kwargs):
        pytest.fail("Second processus créé pendant une résolution")

    monkeypatch.setattr(resolution.subprocess, "Popen", interdit)
    with resolution._VERROU:
        with pytest.raises(resolution._EchecResolution, match="echouee"):
            resolution._resoudre_systeme("ollama.example.test.")


@pytest.mark.parametrize("etape", ["poll", "kill", "wait", "creation_fil", "demarrage_fil"])
def test_interruption_nettoyage_conserve_le_suivi(monkeypatch, etape):
    class Enfant:
        def __init__(self):
            self.stdout = io.BytesIO()
            self.termine = False

        def poll(self):
            interrompre("poll")
            return 0 if self.termine else None

        def kill(self):
            interrompre("kill")

        def wait(self, timeout=None):
            if timeout is None:
                self.termine = True
                return 0
            assert timeout == 0.2
            interrompre("wait")
            if not self.termine:
                raise subprocess.TimeoutExpired("résolveur simulé", timeout)
            return 0

    interruption = KeyboardInterrupt()
    interruptions = []
    recuperations = []
    enfants = []

    def interrompre(point):
        if point == etape and not interruptions:
            interruptions.append(point)
            raise interruption

    class Fil:
        def __init__(self, *, target, daemon):
            assert daemon
            interrompre("creation_fil")
            self.target = target

        def start(self):
            recuperations.append(self.target)
            interrompre("demarrage_fil")

    def ouvrir(*args, **kwargs):
        enfant = Enfant()
        enfants.append(enfant)
        return enfant

    monkeypatch.setattr(resolution, "_RESIDUEL", None)
    monkeypatch.setattr(resolution.subprocess, "Popen", ouvrir)
    monkeypatch.setattr(resolution, "Thread", Fil)
    monkeypatch.setattr(resolution, "_lire_reponse", lambda *_: [[4, "10.0.0.1", 0]])
    monkeypatch.setattr(securite.socket, "socket", lambda *_: pytest.fail("Socket ouverte"))
    _configurer(monkeypatch, DNS, DNS)

    with pytest.raises(KeyboardInterrupt) as capture:
        ollama.interroger_ollama([])
    assert capture.value is interruption
    assert interruptions == [etape]
    assert len(enfants) == 1
    enfant = enfants[0]
    assert resolution._RESIDUEL is enfant
    assert enfant.stdout.closed
    assert not resolution._VERROU.locked()

    for _ in range(2):
        with pytest.raises(securite.ErreurOllama) as capture:
            ollama.interroger_ollama([])
        _verifier_erreur(capture, "ollama_resolution_echouee")
    assert len(enfants) == 1
    assert len(recuperations) == (0 if etape == "creation_fil" else 1)

    if recuperations:
        recuperations[0]()
    else:
        enfant.termine = True

    def ouvrir_termine(*args, **kwargs):
        nouveau = ouvrir(*args, **kwargs)
        nouveau.termine = True
        return nouveau

    monkeypatch.setattr(resolution.subprocess, "Popen", ouvrir_termine)
    origine = securite.autoriser_origine(DNS, DNS)
    assert securite.preparer_connexion(origine).adresse == "10.0.0.1"
    assert len(enfants) == 2
    assert enfants[1].stdout.closed
    assert resolution._RESIDUEL is None
