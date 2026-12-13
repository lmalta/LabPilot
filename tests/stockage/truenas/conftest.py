"""Interdiction des sockets et configuration entièrement synthétique."""

import pytest

from labpilot.stockage.truenas import transport


@pytest.fixture(autouse=True)
def isoler(monkeypatch):
    def interdit(*args, **kwargs):
        pytest.fail("Aucun accès réseau autorisé.")

    monkeypatch.setattr(transport.socket, "socket", interdit)
    monkeypatch.setattr(transport.socket, "getaddrinfo", interdit)
    monkeypatch.delenv("TRUENAS_CA_FILE", raising=False)
    url = "wss://nas.example.test/api/current"
    for nom, valeur in {"URL": url, "URL_AUTORISEE": url, "IP": "192.168.10.8",
                        "UTILISATEUR": "lecture-fictive", "CLE_API": "cle-fictive"}.items():
        monkeypatch.setenv("TRUENAS_" + nom, valeur)
