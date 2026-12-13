"""Aucune résolution, connexion ou lecture de certificat réel."""

from email.message import Message
from http.client import BadStatusLine, IncompleteRead
from io import BytesIO
import socket
import ssl
from unittest.mock import Mock

import pytest

from labpilot.proxmox import proxmox_http
from labpilot.stockage.pbs import ErreurPBS, TransportPBS, transport


ROUTE = "/api2/json/version"
MIO = 1024**2
CONFIG = dict(identite="site-test", url="https://pbs.example.test",
              token_id="audit@pbs!lecture", token_secret="fictif+/%")
CORPS = b'{"data":{"version":"4.0"}}'


class Reponse(BytesIO):
    def __init__(self, donnees=CORPS, statut=200, longueur=True):
        super().__init__(donnees)
        self.status = statut
        self.headers = Message()
        if longueur:
            self.headers["Content-Length"] = str(len(donnees))


@pytest.fixture(autouse=True)
def reseau(monkeypatch):
    def interdit(*args, **kwargs):
        pytest.fail("Accès réel interdit")

    monkeypatch.setattr(socket, "getaddrinfo", interdit)
    monkeypatch.setattr(socket, "create_connection", interdit)
    monkeypatch.setattr(ssl.SSLContext, "load_default_certs", Mock())
    monkeypatch.setattr(ssl.SSLContext, "load_verify_locations", Mock())
    monkeypatch.setattr(proxmox_http, "monotonic", lambda: 100)
    fabrique = Mock()
    fabrique.return_value.getresponse.side_effect = lambda: Reponse()
    monkeypatch.setattr(transport, "HTTPSConnection", fabrique)
    return fabrique


def client(**options):
    return TransportPBS(**{**CONFIG, **options})


def verifier_erreur(code, action):
    with pytest.raises(ErreurPBS) as info:
        action()
    erreur = info.value
    assert erreur.code == code
    assert erreur.__context__ is erreur.__cause__ is None
    for texte in ("fictif", "audit@pbs", "prive", "PBSAPIToken"):
        assert texte not in str(erreur) + repr(erreur) + repr(vars(erreur))


@pytest.mark.parametrize("url,hote,port", [
    ("https://PBS.example.test/", "pbs.example.test", 8007),
    ("https://192.0.2.1:9443", "192.0.2.1", 9443),
    ("https://[2001:db8::1]", "2001:db8::1", 8007),
])
def test_get_direct_et_authentification(reseau, monkeypatch, url, hote, port):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.test:8080")
    c = client(url=url)
    reseau.assert_not_called()
    assert c.lire_donnees(ROUTE) == {"version": "4.0"}
    assert reseau.call_args.args == (hote, port)
    assert reseau.call_args.kwargs["timeout"] == 10
    contexte = reseau.call_args.kwargs["context"]
    assert contexte.check_hostname and contexte.verify_mode == ssl.CERT_REQUIRED
    ssl.SSLContext.load_default_certs.assert_called_once_with(ssl.Purpose.SERVER_AUTH)
    ssl.SSLContext.load_verify_locations.assert_not_called()
    connexion = reseau.return_value
    connexion.request.assert_called_once_with("GET", ROUTE, headers={
        "Authorization": "PBSAPIToken audit@pbs!lecture:fictif%2B%2F%25", "Accept": "application/json",
    })
    connexion.close.assert_called_once()
    assert c.octets_lus == len(CORPS) and c.requetes == 1
    assert "fictif" not in repr(c)


def test_ca_explicite_et_tls(reseau):
    client(ca="autorite-test.pem").lire_donnees(ROUTE)
    ssl.SSLContext.load_verify_locations.assert_called_once_with(cafile="autorite-test.pem")
    ssl.SSLContext.load_default_certs.assert_not_called()
    contexte = reseau.call_args.kwargs["context"]
    assert contexte.check_hostname and contexte.verify_mode == ssl.CERT_REQUIRED


def test_ca_invalide(reseau):
    ssl.SSLContext.load_verify_locations.side_effect = ssl.SSLError("prive")
    verifier_erreur("ca_invalide", lambda: client(ca="prive"))
    reseau.assert_not_called()


def test_identite_liee_a_origine_et_independante_du_jeton():
    cle = client().identite_serveur
    assert len(cle) == 64
    assert cle == client(token_secret="rotation", url="https://PBS.example.test:8007/").identite_serveur
    for options in (dict(identite="autre"), dict(url="https://autre.test"), dict(url="https://pbs.example.test:443")):
        assert cle != client(**options).identite_serveur


@pytest.mark.parametrize("url", [
    None, "", "http://pbs.test", "https://", "https://a:0", "https://a:65536", "https://a:",
    "https://a:abc", "https://a/chemin", "https://a//", "https://a?", "https://a#prive",
    "https://prive@a", "https://a\\b", "https://a\nb", "https://a%20b", "https://[::1]suffixe",
    "https://127.1", "https://[fe80::1%25eth0]", "https://-a", "https://a..b", "https://[::1",
])
def test_url_invalide(reseau, url):
    verifier_erreur("configuration_invalide", lambda: client(url=url))
    reseau.assert_not_called()


@pytest.mark.parametrize("options", [
    {"identite": ""}, {"identite": None}, {"identite": "site/test"}, {"token_id": "lecture"},
    {"token_id": "audit@pbs!nom:prive"}, {"token_id": "audit@pbs!a\r\nX:prive"},
    {"token_secret": ""}, {"token_secret": "prive\n"}, {"token_secret": None}, {"ca": ""},
])
def test_configuration_refusee(reseau, options):
    verifier_erreur("configuration_invalide", lambda: client(**options))
    reseau.assert_not_called()


@pytest.mark.parametrize("route", [
    None, [], "/api2/json/admin/datastore", "/api2/json/nodes/localhost/tasks", ROUTE + "?a=1",
    ROUTE + "/..", ROUTE + "\r\n", "//autre.test", "https://autre.test" + ROUTE,
])
def test_liste_fermee(reseau, route):
    c = client()
    verifier_erreur("route_interdite", lambda: c.lire_donnees(route))
    with pytest.raises(TypeError):
        c.lire_donnees(ROUTE, methode="POST")
    reseau.assert_not_called()
    assert c.requetes == 0


@pytest.mark.parametrize("statut,code", [
    (301, "redirection"), (302, "redirection"), (303, "redirection"), (307, "redirection"),
    (308, "redirection"), (401, "authentification"), (403, "permissions"), (500, "http"), (204, "http"),
])
def test_erreur_http_sans_relance(reseau, statut, code):
    reponse = Reponse(b"prive", statut)
    reponse.headers["Location"] = "https://autre.test/prive"
    reseau.return_value.getresponse.side_effect = [reponse]
    c = client()
    verifier_erreur(code, lambda: c.lire_donnees(ROUTE))
    assert reponse.closed and reseau.call_count == c.requetes == 1 and c.octets_lus == 0
    reseau.return_value.close.assert_called_once()


@pytest.mark.parametrize("exception,code", [
    (ssl.SSLCertVerificationError, "tls"), (ssl.SSLError, "tls"), (TimeoutError, "delai_depasse"),
    (ConnectionError, "connexion"), (BadStatusLine, "connexion"),
])
def test_exception_assainie(reseau, exception, code, capsys, caplog):
    reseau.return_value.request.side_effect = exception("prive " + CONFIG["token_secret"])
    c = client()
    verifier_erreur(code, lambda: c.lire_donnees(ROUTE))
    assert c.requetes == 1 and not caplog.records
    assert capsys.readouterr() == ("", "")
    reseau.return_value.close.assert_called_once()


@pytest.mark.parametrize("corps,code", [
    (b'{"data":{"a":1,"a":2}}', "json_invalide"), (b'{"data":{"a":NaN}}', "json_invalide"),
    (b'{"data":{"a":1e999}}', "json_invalide"), (b'{"data":"\xff"}', "json_invalide"),
    (b'prive', "json_invalide"), (b'[]', "structure_invalide"), (b'{}', "structure_invalide"),
    (b'{"data":null}', "structure_invalide"),
])
def test_decodage_strict(reseau, corps, code):
    reseau.return_value.getresponse.side_effect = [Reponse(corps)]
    c = client()
    verifier_erreur(code, lambda: c.lire_donnees(ROUTE))
    assert c.octets_lus == len(corps)


@pytest.mark.parametrize("champ,valeur", [
    ("Content-Length", "10"), ("Transfer-Encoding", "chunked"), ("Content-Encoding", "gzip"),
])
def test_entetes_ambigus(reseau, champ, valeur):
    reponse = Reponse()
    reponse.headers[champ] = valeur
    reseau.return_value.getresponse.side_effect = [reponse]
    verifier_erreur("structure_invalide", lambda: client().lire_donnees(ROUTE))


def test_limite_appels_echecs_compris(reseau):
    c = client()
    reseau.return_value.request.side_effect = TimeoutError()
    for _ in range(32):
        verifier_erreur("delai_depasse", lambda: c.lire_donnees(ROUTE))
    verifier_erreur("limite_collecte", lambda: c.lire_donnees(ROUTE))
    assert c.requetes == reseau.call_count == 32


def test_limite_cumulee(reseau):
    corps = CORPS.ljust(8 * MIO)
    reseau.return_value.getresponse.side_effect = lambda: Reponse(corps)
    c = client()
    for _ in range(4):
        assert c.lire_donnees(ROUTE)["version"] == "4.0"
    verifier_erreur("limite_collecte", lambda: c.lire_donnees(ROUTE))
    assert c.octets_lus == 32 * MIO and reseau.call_count == 4


@pytest.mark.parametrize("longueur", [False, True])
def test_depassement_corps(reseau, longueur):
    reseau.return_value.getresponse.side_effect = [Reponse(b"x" * (8 * MIO + 1), longueur=longueur)]
    c = client()
    verifier_erreur("limite_collecte", lambda: c.lire_donnees(ROUTE))
    assert c.octets_lus == (0 if longueur else 8 * MIO)


def test_lecture_interrompue(reseau):
    reponse = Reponse()
    reponse.read1 = Mock(side_effect=IncompleteRead(b"prive"))
    reseau.return_value.getresponse.side_effect = [reponse]
    c = client()
    verifier_erreur("connexion", lambda: c.lire_donnees(ROUTE))
    assert c.octets_lus == 5


def test_temps_global(reseau, monkeypatch):
    c = client()
    monkeypatch.setattr(proxmox_http, "monotonic", lambda: 158)
    c.lire_donnees(ROUTE)
    assert reseau.call_args.kwargs["timeout"] == 2
    monkeypatch.setattr(proxmox_http, "monotonic", lambda: 160)
    verifier_erreur("limite_collecte", lambda: c.lire_donnees(ROUTE))
    assert reseau.call_count == 1


def test_expiration_apres_decodage(reseau, monkeypatch):
    c = client()
    decoder = transport.json.loads

    def lent(*args, **kwargs):
        resultat = decoder(*args, **kwargs)
        monkeypatch.setattr(proxmox_http, "monotonic", lambda: 161)
        return resultat

    monkeypatch.setattr(transport.json, "loads", lent)
    verifier_erreur("limite_collecte", lambda: c.lire_donnees(ROUTE))
    assert c.octets_lus == len(CORPS)
