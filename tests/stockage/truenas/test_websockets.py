"""ClientProtocol réel face à un pair RFC 6455 entièrement en mémoire."""

import base64
import hashlib
import warnings
from importlib.util import find_spec
from unittest.mock import MagicMock

import pytest

from labpilot.stockage.truenas import transport


@pytest.fixture(scope="module")
def bibliotheque():
    if find_spec("websockets") is None:
        raison = "websockets 17.4 absent du venv, qualification ClientProtocol non exécutée"
        warnings.warn(raison, pytest.PytestWarning)
        pytest.skip(raison)
    import websockets

    assert websockets.__version__ == "17.4"
    return websockets


@pytest.fixture
def session(bibliotheque):
    proto = transport._protocole("wss://nas.example.test/api/current")
    canal = MagicMock()
    session = transport.Session(canal, proto, transport.monotonic() + 6)
    proto.send_request(proto.connect())
    return session


def ouvrir(session):
    def repondre(taille):
        demande = session.canal.sendall.call_args.args[0]
        assert demande.startswith(b"GET /api/current HTTP/1.1\r\n")
        cle = next(l.split(b": ", 1)[1] for l in demande.splitlines() if l.startswith(b"Sec-WebSocket-Key:"))
        accept = base64.b64encode(hashlib.sha1(cle + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
        return (b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n")

    session.canal.recv.side_effect = repondre
    session.recevoir(session.fin, ouverture=True)
    assert session.protocole.state.name == "OPEN"


def verifier_trame(session, opcode, contenu):
    bloc = session.canal.sendall.call_args.args[0]
    assert bloc[:2] == bytes([128 | opcode, 128 | len(contenu)])
    masque = bloc[2:6]
    assert bytes(v ^ masque[i % 4] for i, v in enumerate(bloc[6:])) == contenu


def test_handshake_fragments_ping_pong_fermeture(session):
    ouvrir(session)
    session.canal.recv.side_effect = [b"\x01\x02ab", b"\x89\x01p", b"\x8a\x01q\x80\x02cd"]
    assert session.recevoir(session.fin) == b"abcd"
    verifier_trame(session, 10, b"p")
    session.protocole.send_close(1000)
    session.envoyer(session.fin)
    verifier_trame(session, 8, b"\x03\xe8")
    session.protocole.receive_data(b"\x88\x02\x03\xe8")
    session.protocole.receive_eof()
    assert session.protocole.state.name == "CLOSED"


@pytest.mark.parametrize("reponse", [
    b"302 Found\r\nLocation: wss://ailleurs.example.test/\r\nContent-Length: 0",
    b"101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Accept: faux",
])
def test_handshake_refuse(session, reponse):
    session.canal.recv.side_effect = [b"HTTP/1.1 " + reponse + b"\r\n\r\n"]
    with pytest.raises(transport.Echec, match="protocole_invalide"):
        session.recevoir(session.fin, ouverture=True)
    assert session.canal.sendall.call_count == 1


@pytest.mark.parametrize("trame", [
    b"\x80\x00", b"\x81\x80abcd", b"\x82\x00", b"\x88\x00",
    b"\x81\x7f" + (transport._MESSAGE + 1).to_bytes(8, "big"),
])
def test_protocole_ou_taille_refuses(session, trame):
    ouvrir(session)
    session.canal.recv.side_effect = [trame]
    with pytest.raises(transport.Echec, match="protocole_invalide"):
        session.recevoir(session.fin)


def test_limite_fragments(session, monkeypatch):
    ouvrir(session)
    monkeypatch.setattr(transport, "_MAX_TRAMES", 2)
    session.canal.recv.side_effect = [b"\x01\x01a\x80\x01b"]
    with pytest.raises(transport.Echec, match="limite_collecte"):
        session.recevoir(session.fin)
