import ssl
from email.message import Message
from io import BytesIO
from urllib.error import URLError
from urllib.request import AbstractHTTPHandler
from urllib.response import addinfourl
from unittest.mock import patch

import pytest

from labpilot.proxmox.proxmox_http import BudgetHTTP, ErreurProxmox, TransportProxmox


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


def test_plafonds_et_reponses_rejetees(contexte_tls):
    budget = BudgetHTTP(par_reponse=16, total=20, secondes=60)
    client = transport()
    corps = iter((b"xx", b"[]", b'{"data":[]}', b"x" * 50))

    def simuler(requete, timeout):
        return reponse(requete, 200, next(corps))

    with patch.object(client._opener, "open", side_effect=simuler) as ouvrir:
        for code in ("json_invalide", "structure_invalide"):
            with pytest.raises(ErreurProxmox) as erreur:
                client.lire_donnees(API, budget=budget)
            verifier_diagnostic(erreur, code)
        assert budget.restant == 16
        assert client.lire_donnees(API, budget=budget) == []
        assert budget.restant == 5
        for _ in range(2):
            with pytest.raises(ErreurProxmox) as erreur:
                client.lire_donnees(API, budget=budget)
            verifier_diagnostic(erreur, "limite_collecte")
        assert budget.restant == 0 and ouvrir.call_count == 4


@pytest.mark.parametrize("longueur,code,lu", [(None, "limite_collecte", 11), ("12", "limite_collecte", 0),
                                             ("11", None, 11), ("invalide", "structure_invalide", 0)])
def test_limite_individuelle(contexte_tls, longueur, code, lu):
    budget = BudgetHTTP(par_reponse=11, total=50, secondes=60)

    def ouvrir(requete, timeout):
        rep = reponse(requete, 200, b'{"data":[]}')
        if longueur is not None:
            rep.headers["Content-Length"] = longueur
        return rep

    client = transport()
    with patch.object(client._opener, "open", side_effect=ouvrir):
        if code:
            with pytest.raises(ErreurProxmox) as erreur:
                client.lire_donnees(API, budget=budget)
            verifier_diagnostic(erreur, code)
        else:
            assert client.lire_donnees(API, budget=budget) == []
    assert budget.restant == 50 - lu


def test_delai_restant_et_expiration_en_lecture(contexte_tls, monkeypatch):
    temps = [0]
    monkeypatch.setattr("labpilot.proxmox.proxmox_http.monotonic", lambda: temps[0])
    budget = BudgetHTTP(par_reponse=100, total=200, secondes=60)
    temps[0] = 58

    def ouvrir(requete, timeout):
        assert timeout == 2
        rep = reponse(requete, 200, b'{"data":[]}')
        def lire(taille):
            temps[0] = 61
            return rep.read(taille)
        rep.read1 = lire
        return rep

    client = transport()
    with patch.object(client._opener, "open", side_effect=ouvrir) as appel:
        for _ in range(2):
            with pytest.raises(ErreurProxmox) as erreur:
                client.lire_donnees(API, budget=budget)
            verifier_diagnostic(erreur, "limite_collecte")
    assert appel.call_count == 1 and budget.restant == 189


def test_lecture_interrompue(contexte_tls):
    from http.client import IncompleteRead

    def ouvrir(requete, timeout):
        rep = reponse(requete, 200, b"")
        def lire(taille):
            raise IncompleteRead(b"abc")
        rep.read1 = lire
        return rep

    client = transport()
    budget = BudgetHTTP(par_reponse=100, total=200, secondes=60)
    with patch.object(client._opener, "open", side_effect=ouvrir):
        with pytest.raises(ErreurProxmox) as erreur:
            client.lire_donnees(API, budget=budget)
    verifier_diagnostic(erreur, "connexion")
    assert budget.restant == 197


def test_budget_cles_dupliquees(contexte_tls):
    corps = b'{"data":[{"disable":1,"disable":0}]}'
    budget = BudgetHTTP(par_reponse=100, total=100, secondes=60)
    client = transport()
    with patch.object(client._opener, "open", side_effect=lambda req, timeout: reponse(req, 200, corps)):
        with pytest.raises(ErreurProxmox) as erreur:
            client.lire_donnees(API, budget=budget)
    verifier_diagnostic(erreur, "json_invalide")
    assert budget.restant == 100 - len(corps)


@pytest.mark.parametrize("statut,code", [(302, "redirection"), (401, "authentification"), (403, "permissions")])
def test_budget_protections_conservees(contexte_tls, statut, code):
    def simuler(_handler, _connexion, requete, **options):
        assert not requete.has_proxy() and options["context"] is contexte_tls
        assert requete.timeout == 10 and requete.get_method() == "GET"
        return reponse(requete, statut, b"corps-sensible", "https://autre.example/")

    budget = BudgetHTTP(par_reponse=100, total=100, secondes=60)
    with patch.object(AbstractHTTPHandler, "do_open", autospec=True, side_effect=simuler) as appel:
        with pytest.raises(ErreurProxmox) as erreur:
            transport().lire_donnees(API, budget=budget)
        appel.assert_called_once()
    verifier_diagnostic(erreur, code)
    assert budget.restant == 100  # Corps non lu.
