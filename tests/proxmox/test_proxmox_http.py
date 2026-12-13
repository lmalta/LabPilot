import ssl
from email.message import Message
from io import BytesIO
from urllib.error import URLError
from urllib.request import AbstractHTTPHandler
from urllib.response import addinfourl
from unittest.mock import patch

import pytest

from labpilot.proxmox.proxmox_http import ErreurProxmox, TransportProxmox


URL = "https://pve.example:8006"
API = "/api2/json/cluster/resources"
SECRET = "secret-proxmox-fictif"


@pytest.fixture
def contexte_tls(monkeypatch):
    contexte = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    monkeypatch.setattr("labpilot.proxmox.proxmox_http.os.path.isfile", lambda _: True)
    monkeypatch.setattr("labpilot.proxmox.proxmox_http.ssl.create_default_context", lambda *, cafile: contexte)
    return contexte


def transport(url=URL):
    return TransportProxmox(url, "test@pve!readonly", SECRET, "ca-fictive.pem")


def reponse(requete, statut, corps, destination=None):
    entetes = Message()
    entetes["X-Diagnostic"] = "entete-sensible-fictive"
    if destination is not None:
        entetes["Location"] = destination
    resultat = addinfourl(BytesIO(corps), entetes, requete.full_url, statut)
    resultat.msg = "motif-sensible-fictif"
    return resultat


def verifier_diagnostic(erreur, code):
    assert erreur.value.code == code
    assert erreur.value.__context__ is None
    assert erreur.value.__cause__ is None
    for marqueur in (SECRET, URL, "entete-sensible", "corps-sensible", "motif-sensible"):
        assert marqueur not in str(erreur.value)


@pytest.mark.parametrize("statut", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("destination", ["/ailleurs", "https://autre.example", "http://pve.example", None])
@pytest.mark.parametrize("methode", ["GET", "POST"])
def test_refuse_redirections_authentifiees(contexte_tls, statut, destination, methode):
    def repondre(_handler, _connexion, requete, **options):
        assert requete.get_method() == methode
        assert requete.get_header("Authorization") == f"PVEAPIToken=test@pve!readonly={SECRET}"
        assert requete.timeout == 10
        assert options["context"] is contexte_tls
        assert contexte_tls.check_hostname
        assert contexte_tls.verify_mode == ssl.CERT_REQUIRED
        return reponse(requete, statut, b"corps-sensible", destination)

    with patch.object(AbstractHTTPHandler, "do_open", autospec=True, side_effect=repondre) as appel:
        with pytest.raises(ErreurProxmox) as erreur:
            transport().lire_donnees(API, methode=methode)
        appel.assert_called_once()

    verifier_diagnostic(erreur, "redirection")


@pytest.mark.parametrize(("statut", "corps", "code"), [
    (200, b"corps-sensible", "json_invalide"),
    (200, b"\xff", "json_invalide"),
    (200, b'{"data": NaN}', "json_invalide"),
    (200, b'{"data": Infinity}', "json_invalide"),
    (200, b'{"data": -Infinity}', "json_invalide"),
    (200, b'{"data": 1e999}', "json_invalide"),
    (200, b'{"corps-sensible": true}', "structure_invalide"),
    (200, b"[]", "structure_invalide"),
    (401, b"corps-sensible", "authentification"),
    (403, b"corps-sensible", "permissions"),
    (503, b"corps-sensible", "http"),
    (300, b"corps-sensible", "redirection"),
])
def test_diagnostics_reponse(contexte_tls, statut, corps, code):
    def repondre(_handler, _connexion, requete, **_options):
        return reponse(requete, statut, corps)

    with patch.object(AbstractHTTPHandler, "do_open", autospec=True, side_effect=repondre):
        with pytest.raises(ErreurProxmox) as erreur:
            transport().lire_donnees(API)
    verifier_diagnostic(erreur, code)


@pytest.mark.parametrize(("exception", "code"), [
    (TimeoutError(SECRET), "delai_depasse"),
    (URLError(TimeoutError(SECRET)), "delai_depasse"),
    (URLError(ssl.SSLCertVerificationError(SECRET)), "tls"),
    (ssl.SSLError(SECRET), "tls"),
    (URLError(SECRET), "connexion"),
])
def test_diagnostics_transport(contexte_tls, exception, code):
    with patch.object(AbstractHTTPHandler, "do_open", side_effect=exception):
        with pytest.raises(ErreurProxmox) as erreur:
            transport().lire_donnees(API)
    verifier_diagnostic(erreur, code)


def test_ca_invalide(contexte_tls):
    with patch("labpilot.proxmox.proxmox_http.ssl.create_default_context", side_effect=ssl.SSLError(SECRET)):
        with pytest.raises(ErreurProxmox) as erreur:
            transport()
    verifier_diagnostic(erreur, "ca_invalide")


@pytest.mark.parametrize("url", [
    "http://pve.example",
    f"https://utilisateur:{SECRET}@pve.example",
    "https://pve.example:invalide",
    "https://pve.example?parametre=valeur",
])
def test_url_invalide(url):
    with patch("labpilot.proxmox.proxmox_http.ssl.create_default_context") as creer_contexte:
        with pytest.raises(ErreurProxmox) as erreur:
            transport(url)
        creer_contexte.assert_not_called()
    verifier_diagnostic(erreur, "configuration_invalide")


def test_le_transport_detache_aussi_le_contexte_de_l_appelant(contexte_tls):
    try:
        raise RuntimeError("marqueur-fictif-chez-appelant")
    except RuntimeError:
        with patch.object(AbstractHTTPHandler, "do_open", side_effect=URLError(SECRET)):
            with pytest.raises(ErreurProxmox) as erreur:
                transport().lire_donnees(API)
    verifier_diagnostic(erreur, "connexion")
