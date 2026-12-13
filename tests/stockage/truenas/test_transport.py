import json
import ssl
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from labpilot.stockage.truenas import etat_stockage_truenas, transport
from labpilot.stockage.truenas.api import LECTURES_2510, verifier_appel
from labpilot.stockage.truenas.transport import Configuration, Echec


def codes():
    return {d["code"] for d in etat_stockage_truenas()["diagnostics"]}


@pytest.mark.parametrize("url", [
    "ws://nas/api/current", "wss://nom@nas/api/current", "wss://nas/api/current?auth=x",
    "wss://nas/websocket", "wss://nas/api/current#x", "wss://nas:0/api/current", "wss://nas:99999/api/current",
    "wss://192.168.10.9/api/current", "wss://nás/api/current", "wss://nas./api/current",
])
def test_url_interdite_meme_si_configuree(monkeypatch, url):
    monkeypatch.setenv("TRUENAS_URL", url)
    monkeypatch.setenv("TRUENAS_URL_AUTORISEE", url)
    with pytest.raises(Echec):
        Configuration.charger()


@pytest.mark.parametrize("adresse", ["127.0.0.1", "::1", "169.254.1.1", "8.8.8.8", "::ffff:192.168.10.8", "nas"])
def test_adresse_interdite(monkeypatch, adresse):
    monkeypatch.setenv("TRUENAS_IP", adresse)
    with pytest.raises(Echec):
        Configuration.charger()


def test_configuration_protegee(monkeypatch):
    assert "cle-fictive" not in repr(Configuration.charger())
    monkeypatch.setenv("TRUENAS_URL_AUTORISEE", "wss://autre/api/current")
    assert "configuration_invalide" in codes()
    monkeypatch.delenv("TRUENAS_CLE_API")
    assert "configuration_absente" in codes()


def test_liste_fermee_et_parametres():
    assert [lecture.methode for lecture in LECTURES_2510] == [
        "pool.query", "disk.query", "pool.dataset.query", "pool.snapshot.query",
        "pool.scrub.query", "replication.query",
    ]
    for rang, lecture in enumerate(LECTURES_2510, 2):
        params = lecture.parametres()
        verifier_appel(lecture.methode, params, rang)
        assert params[1]["limit"] == lecture.limite + 1
        assert not set(params[1]["select"]) & {"serial", "passwd", "ssh_credentials", "path"}
        params[1]["extra"] = {"passwords": True}
        with pytest.raises(Echec):
            verifier_appel(lecture.methode, params, rang)
    for methode in ("replication.run", "pool.scrub.run", "smart.test.manual_test", "zfs.snapshot.query"):
        with pytest.raises(Echec):
            verifier_appel(methode, [], 2)


class Protocole:
    handshake_exc = parser_exc = None

    def __init__(self):
        self.state = SimpleNamespace(name="CONNECTING")
        self.sent = []
        self.pending = []
        self.status = 101

    def connect(self):
        return b"handshake"

    def send_request(self, requete):
        self.pending.append(requete)

    def send_text(self, requete):
        self.sent.append(json.loads(requete))
        self.pending.append(requete)

    def send_close(self, code):
        self.state.name = "CLOSED"
        self.pending.append(b"close")

    def data_to_send(self):
        blocs, self.pending = self.pending, []
        return blocs

    def receive_data(self, bloc):
        self.bloc = bloc

    def events_received(self):
        if self.state.name == "CONNECTING":
            self.state.name = "OPEN"
            return [SimpleNamespace(status_code=self.status)]
        return [SimpleNamespace(opcode=SimpleNamespace(name="TEXT"), data=self.bloc, fin=True)]


@pytest.fixture
def simulation(monkeypatch):
    proto = Protocole()
    brut = MagicMock()
    brut.__enter__.return_value = brut
    brut.getpeername.return_value = ("192.168.10.8", 443)
    canal = MagicMock()
    canal.__enter__.return_value = canal
    contexte = MagicMock()
    contexte.wrap_socket.return_value = canal
    monkeypatch.setattr(transport.socket, "socket", lambda *args: brut)
    monkeypatch.setattr(transport.ssl, "SSLContext", lambda mode: contexte if mode == ssl.PROTOCOL_TLS_CLIENT
                        else pytest.fail("TLS client obligatoire"))
    monkeypatch.setattr(transport, "_protocole", lambda url: proto)
    return SimpleNamespace(proto=proto, brut=brut, canal=canal, contexte=contexte)


def reponse(identifiant, valeur):
    return json.dumps({"jsonrpc": "2.0", "id": identifiant, "result": valeur}).encode()


def test_session_simulee_complete(simulation, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://inaccessible.invalid")
    simulation.canal.recv.side_effect = [
        b"ouverture", reponse(1, {"response_type": "SUCCESS"}), reponse(2, "TrueNAS-25.10.7"),
        *(reponse(i, []) for i in range(3, 9)),
    ]
    resultat = etat_stockage_truenas()
    assert resultat["statut"] == "complete"
    simulation.brut.connect.assert_called_once_with(("192.168.10.8", 443))
    simulation.contexte.wrap_socket.assert_called_once_with(simulation.brut, server_hostname="nas.example.test")
    simulation.contexte.load_default_certs.assert_called_once_with()
    assert simulation.contexte.hostname_checks_common_name is False
    assert [r["id"] for r in simulation.proto.sent] == list(range(1, 9))
    assert simulation.proto.sent[0]["params"][0]["mechanism"] == "API_KEY_PLAIN"
    assert simulation.proto.state.name == "CLOSED"
    assert simulation.canal.__exit__.called and simulation.brut.__exit__.called


def test_pair_inattendu(simulation):
    simulation.brut.getpeername.return_value = ("192.168.10.9", 443)
    assert "destination_refusee" in codes()
    assert not simulation.contexte.wrap_socket.called and simulation.brut.__exit__.called


def test_tls_invalide(simulation):
    simulation.contexte.wrap_socket.side_effect = ssl.SSLCertVerificationError("prive")
    assert "tls" in codes()
    assert simulation.brut.__exit__.called and not simulation.proto.sent


def test_aucune_redirection(simulation):
    simulation.proto.status = 302
    simulation.canal.recv.return_value = b"redirection"
    assert "protocole_invalide" in codes()
    assert not simulation.proto.sent and simulation.canal.__exit__.called


@pytest.mark.parametrize("bloc", [
    reponse(True, {}), reponse(2, {}), reponse("1", {}), b"[]", b'{"id":1,"result":true}',
    b'{"jsonrpc":"2.0","id":1,"result":1,"error":{}}', b'{"jsonrpc":"2.0","id":1,"error":null}',
    b'{"jsonrpc":"2.0","method":"notification"}',
])
def test_correlation_stricte(simulation, bloc):
    simulation.canal.recv.side_effect = [b"ok", bloc]
    assert "protocole_invalide" in codes()
    assert len(simulation.proto.sent) == 1 and simulation.canal.__exit__.called


@pytest.mark.parametrize("bloc", [b'{"id":1,"id":1}', b'{"result":NaN}', b'{"result":1e999}', b"\xff", b"{"])
def test_json_invalide(simulation, bloc):
    simulation.canal.recv.side_effect = [b"ok", bloc]
    assert "json_invalide" in codes() and simulation.canal.__exit__.called


def test_erreur_rpc_sans_echo(simulation):
    simulation.canal.recv.side_effect = [
        b"ok", reponse(1, {"response_type": "SUCCESS"}), reponse(2, "TrueNAS-25.10.5"),
        b'{"jsonrpc":"2.0","id":3,"error":{"code":-32601,"message":"prive","data":{"trace":"prive"}}}',
        *(reponse(i, []) for i in range(4, 9)),
    ]
    resultat = etat_stockage_truenas()
    assert resultat["statut"] == "partielle" and "prive" not in json.dumps(resultat)
    assert "methode_indisponible" in {d["code"] for d in resultat["diagnostics"]}


@pytest.mark.parametrize("borne", ["_MESSAGE", "_MAX_TRAMES", "_VOLUME", "_MAX_APPELS"])
def test_budgets(simulation, monkeypatch, borne):
    monkeypatch.setattr(transport, borne, 0 if borne == "_MAX_APPELS" else 1)
    simulation.canal.recv.side_effect = [b"x", b"xx"]
    assert "limite_collecte" in codes() and simulation.canal.__exit__.called


def test_delai_et_fermeture(simulation):
    simulation.canal.recv.side_effect = TimeoutError("prive")
    assert "delai_depasse" in codes() and simulation.canal.__exit__.called


def test_fragments_et_ping(simulation):
    proto = simulation.proto
    proto.state.name = "OPEN"
    simulation.canal.recv.side_effect = [b"a", b"b"]

    def trame(op, data, fin=True):
        return SimpleNamespace(opcode=SimpleNamespace(name=op), data=data, fin=fin)

    proto.events_received = MagicMock(side_effect=[
        [trame("TEXT", b"ab", False), trame("PING", b"")], [trame("CONT", b"cd")],
    ])
    fin = transport.monotonic() + 6
    session = transport.Session(simulation.canal, proto, fin)
    assert session.recevoir(fin) == b"abcd"
    assert session.trames == 3


def test_budget_global_expire(simulation, monkeypatch):
    monkeypatch.setattr(transport, "monotonic", lambda: 31)
    session = transport.Session(simulation.canal, simulation.proto, 30)
    session.appels = 1
    with pytest.raises(Echec, match="delai_depasse"):
        session.echanger("system.version", [])
    simulation.canal.sendall.assert_not_called()
    simulation.canal.recv.assert_not_called()


def test_dependance_absente(monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "websockets.client", None)
    monkeypatch.setattr(transport.socket, "socket", lambda *args: pytest.fail("Connexion inattendue"))
    assert "dependance_absente" in codes()


def test_chargement_central_simule(monkeypatch):
    import runpy
    import dotenv
    from labpilot.commun import configuration

    monkeypatch.delenv("TRUENAS_UTILISATEUR")
    chargeur = MagicMock(side_effect=lambda: monkeypatch.setenv("TRUENAS_UTILISATEUR", "fictif"))
    monkeypatch.setattr(dotenv, "load_dotenv", chargeur)
    module = runpy.run_path(configuration.__file__)
    chargeur.assert_called_once_with()
    monkeypatch.setattr(transport, "variables_truenas", module["variables_truenas"])
    assert Configuration.charger().utilisateur == "fictif"


@pytest.mark.parametrize("hote", ["nas.example.test", "192.168.10.8"])
@pytest.mark.parametrize("ca", ["", "/fictif/ca.pem"])
def test_identite_tls_et_ip_epinglee(simulation, monkeypatch, hote, ca):
    for nom in ("TRUENAS_URL", "TRUENAS_URL_AUTORISEE"):
        monkeypatch.setenv(nom, f"wss://{hote}/api/current")
    monkeypatch.setenv("TRUENAS_CA_FILE", ca)
    simulation.canal.recv.return_value = b"ok"
    with transport.ouvrir(Configuration.charger()):
        pass
    simulation.brut.connect.assert_called_once_with(("192.168.10.8", 443))
    contexte = simulation.contexte
    contexte.wrap_socket.assert_called_once_with(simulation.brut, server_hostname=hote)
    assert contexte.minimum_version == ssl.TLSVersion.TLSv1_2
    assert contexte.verify_mode == ssl.CERT_REQUIRED and contexte.check_hostname is True
    assert contexte.hostname_checks_common_name is False
    if ca:
        contexte.load_verify_locations.assert_called_once_with(cafile=ca)
        contexte.load_default_certs.assert_not_called()
    else:
        contexte.load_default_certs.assert_called_once_with()
        contexte.load_verify_locations.assert_not_called()


def test_ca_invalide_sans_repli(simulation, monkeypatch):
    monkeypatch.setenv("TRUENAS_CA_FILE", "relatif.pem")
    assert "configuration_invalide" in codes()
    monkeypatch.setenv("TRUENAS_CA_FILE", "/fictif/ca.pem")
    simulation.contexte.load_verify_locations.side_effect = FileNotFoundError("/fictif/ca.pem")
    assert "tls" in codes()
    simulation.contexte.load_default_certs.assert_not_called()
    simulation.brut.connect.assert_not_called()
