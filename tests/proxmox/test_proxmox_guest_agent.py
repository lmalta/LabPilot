import json
from unittest.mock import MagicMock, patch

import pytest

from labpilot.proxmox.proxmox_guest_agent import (
    ErreurCollectePaquetsDebian,
    inventaire_paquets_debian_proxmox,
)


SORTIE_DPKG = (
    "openssh-server\t1:9.2p1-2+deb12u7\topenssh\t1:9.2p1-2+deb12u7\n"
    "libc6:amd64\t2.36-9+deb12u10\tglibc\t2.36-9+deb12u10\n"
)


def reponse_json(donnees):
    reponse = MagicMock()
    reponse.__enter__.return_value = reponse
    reponse.__exit__.return_value = False
    reponse.read.return_value = json.dumps({"data": donnees}).encode()
    reponse.__iter__.return_value = iter([])
    reponse.headers = {}
    reponse.read.return_value = json.dumps({"data": donnees}).encode()
    reponse.__enter__.return_value.__class__ = MagicMock
    return reponse


def reponse_json_load(donnees):
    reponse = MagicMock()
    reponse.__enter__.return_value = reponse
    reponse.__exit__.return_value = False
    reponse.read.return_value = json.dumps({"data": donnees}).encode()
    return reponse


@patch("labpilot.proxmox.proxmox_http.ssl.create_default_context")
@patch("labpilot.proxmox.proxmox_http.urllib.request.OpenerDirector.open")
@patch("labpilot.proxmox.proxmox_guest_agent.time.sleep")
def test_collecte_reussie(mock_sleep, mock_urlopen, mock_tls):
    demarrage = reponse_json_load({"pid": 123})
    termine = reponse_json_load({
        "exited": 1,
        "exitcode": 0,
        "out-truncated": 0,
        "out-data": SORTIE_DPKG,
    })
    mock_urlopen.side_effect = [demarrage, termine]

    with (
        patch("labpilot.proxmox.proxmox_guest_agent.PROXMOX_URL", "https://pve.example:8006"),
        patch("labpilot.proxmox.proxmox_guest_agent.PROXMOX_TOKEN_ID", "labpilot@pve!readonly"),
        patch("labpilot.proxmox.proxmox_guest_agent.PROXMOX_TOKEN_SECRET", "secret"),
        patch("labpilot.proxmox.proxmox_guest_agent.PROXMOX_CA_FILE", "/tmp/ca.pem"),
        patch("labpilot.proxmox.proxmox_http.os.path.isfile", return_value=True),
    ):
        paquets = inventaire_paquets_debian_proxmox("maltas", 401)

    assert len(paquets) == 2
    assert paquets[0]["nom"] == "openssh-server"
    assert paquets[1]["paquet_source"] == "glibc"
    demarrage, suivi = [appel.args[0] for appel in mock_urlopen.call_args_list]
    assert demarrage.get_method() == "POST"
    assert demarrage.full_url.endswith("/nodes/maltas/qemu/401/agent/exec")
    assert b"dpkg-query" in demarrage.data
    assert suivi.get_method() == "GET"
    assert suivi.full_url.endswith("/nodes/maltas/qemu/401/agent/exec-status?pid=123")


@pytest.mark.parametrize("vmid", [0, -1, True, "401", None])
def test_refuse_vmid_invalide(vmid):
    with pytest.raises(ValueError):
        inventaire_paquets_debian_proxmox("maltas", vmid)


@pytest.mark.parametrize("noeud", ["", "../root", "mal tas", "nœud"])
def test_refuse_noeud_invalide(noeud):
    with pytest.raises(ValueError):
        inventaire_paquets_debian_proxmox(noeud, 401)


@patch("labpilot.proxmox.proxmox_http.ssl.create_default_context")
@patch("labpilot.proxmox.proxmox_http.urllib.request.OpenerDirector.open")
def test_refuse_code_retour_non_nul(mock_urlopen, mock_tls):
    mock_urlopen.return_value = reponse_json_load({"pid": 123})
    mock_urlopen.side_effect = [
        reponse_json_load({"pid": 123}),
        reponse_json_load({
            "exited": 1,
            "exitcode": 1,
            "out-truncated": 0,
            "out-data": "",
        }),
    ]

    with (
        patch("labpilot.proxmox.proxmox_guest_agent.PROXMOX_URL", "https://pve.example:8006"),
        patch("labpilot.proxmox.proxmox_guest_agent.PROXMOX_TOKEN_ID", "labpilot@pve!readonly"),
        patch("labpilot.proxmox.proxmox_guest_agent.PROXMOX_TOKEN_SECRET", "secret"),
        patch("labpilot.proxmox.proxmox_guest_agent.PROXMOX_CA_FILE", "/tmp/ca.pem"),
        patch("labpilot.proxmox.proxmox_http.os.path.isfile", return_value=True),
    ):
        with pytest.raises(ErreurCollectePaquetsDebian, match="a échoué"):
            inventaire_paquets_debian_proxmox("maltas", 401)


@patch("labpilot.proxmox.proxmox_http.ssl.create_default_context")
@patch("labpilot.proxmox.proxmox_http.urllib.request.OpenerDirector.open")
def test_refuse_sortie_tronquee(mock_urlopen, mock_tls):
    mock_urlopen.side_effect = [
        reponse_json_load({"pid": 123}),
        reponse_json_load({
            "exited": 1,
            "exitcode": 0,
            "out-truncated": 1,
            "out-data": SORTIE_DPKG,
        }),
    ]

    with (
        patch("labpilot.proxmox.proxmox_guest_agent.PROXMOX_URL", "https://pve.example:8006"),
        patch("labpilot.proxmox.proxmox_guest_agent.PROXMOX_TOKEN_ID", "labpilot@pve!readonly"),
        patch("labpilot.proxmox.proxmox_guest_agent.PROXMOX_TOKEN_SECRET", "secret"),
        patch("labpilot.proxmox.proxmox_guest_agent.PROXMOX_CA_FILE", "/tmp/ca.pem"),
        patch("labpilot.proxmox.proxmox_http.os.path.isfile", return_value=True),
    ):
        with pytest.raises(ErreurCollectePaquetsDebian, match="tronqué"):
            inventaire_paquets_debian_proxmox("maltas", 401)


def test_collecteur_debian_transmet_un_refus_assaini():
    from io import BytesIO
    from urllib.error import HTTPError

    with (
        patch("labpilot.proxmox.proxmox_guest_agent.PROXMOX_URL", "https://pve.example:8006"),
        patch("labpilot.proxmox.proxmox_guest_agent.PROXMOX_TOKEN_ID", "labpilot@pve!readonly"),
        patch("labpilot.proxmox.proxmox_guest_agent.PROXMOX_TOKEN_SECRET", "secret-fictif"),
        patch("labpilot.proxmox.proxmox_http.os.path.isfile", return_value=True),
        patch("labpilot.proxmox.proxmox_http.ssl.create_default_context"),
        patch(
            "labpilot.proxmox.proxmox_http.urllib.request.OpenerDirector.open",
            side_effect=HTTPError(
                "https://pve.example:8006", 403, "secret-fictif", {},
                BytesIO(b"corps-sensible-fictif"),
            ),
        ) as ouvrir,
    ):
        with pytest.raises(ErreurCollectePaquetsDebian) as erreur:
            inventaire_paquets_debian_proxmox("maltas", 401)

    assert str(erreur.value) == "Permissions Proxmox insuffisantes (HTTP 403)."
    assert erreur.value.__context__ is None
    assert erreur.value.__cause__ is None
    ouvrir.assert_called_once()


@pytest.mark.parametrize("code_retour", [None, False, 0.0, "0", "marqueur-fictif", {}])
def test_refuse_un_code_retour_non_entier_sans_le_divulguer(code_retour):
    termine = reponse_json_load({
        "exited": 1,
        "exitcode": code_retour,
        "out-data": SORTIE_DPKG,
    })

    with (
        patch("labpilot.proxmox.proxmox_guest_agent.PROXMOX_URL", "https://pve.example:8006"),
        patch("labpilot.proxmox.proxmox_guest_agent.PROXMOX_TOKEN_ID", "exemple@pve!readonly"),
        patch("labpilot.proxmox.proxmox_guest_agent.PROXMOX_TOKEN_SECRET", "secret-fictif"),
        patch("labpilot.proxmox.proxmox_http.os.path.isfile", return_value=True),
        patch("labpilot.proxmox.proxmox_http.ssl.create_default_context"),
        patch(
            "labpilot.proxmox.proxmox_http.urllib.request.OpenerDirector.open",
            side_effect=[reponse_json_load({"pid": 123}), termine],
        ),
        pytest.raises(
            ErreurCollectePaquetsDebian, match="^Code retour du Guest Agent absent ou invalide[.]$"
        ),
    ):
        inventaire_paquets_debian_proxmox("pve-exemple", 401)
