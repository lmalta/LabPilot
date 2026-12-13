from unittest.mock import Mock, call

import pytest

from labpilot.reseau import audit_mac_proxmox, reseau_local, reseau_proxmox
from labpilot.agent.agent import executer_outil
from labpilot.reseau.audit_mac_collecte import _Collecte
from labpilot.bridge.bridge import traiter_requete
from labpilot.proxmox.proxmox_http import ErreurProxmox
from labpilot.agent.tools import DEFINITIONS_OUTILS, OUTILS


@pytest.mark.parametrize(("nom", "parametres", "requis"), [
    ("etat_reseau_local", {}, []),
    ("inventaire_reseau_noeud_proxmox", {"noeud": {"type": "string"}}, ["noeud"]),
    ("inventaire_reseau_invite_proxmox", {
        "vmid": {"type": "integer", "minimum": 1, "maximum": 2**53 - 1},
        "observer": {"type": "boolean", "default": False},
    }, ["vmid"]),
    ("audit_mac_proxmox", {}, []),
])
def test_schema_des_outils_reseau(nom, parametres, requis):
    assert callable(OUTILS[nom])
    definition, = [d for d in DEFINITIONS_OUTILS if d["function"]["name"] == nom]
    assert definition["type"] == "function"
    schema = definition["function"]["parameters"]
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert schema["required"] == requis
    assert schema["properties"].keys() == parametres.keys()
    for cle, attendus in parametres.items():
        assert {champ: schema["properties"][cle][champ] for champ in attendus} == attendus


@pytest.fixture
def bornes_collecte(monkeypatch):
    lancer = Mock(side_effect=AssertionError("Commande réseau non simulée."))
    transport = Mock(side_effect=AssertionError("Connexion réseau non simulée."))
    audit = Mock(side_effect=AssertionError("Audit non simulé."))
    monkeypatch.setattr(reseau_local, "_lire_commande", lancer)
    monkeypatch.setattr(reseau_proxmox, "_transport_proxmox", transport)
    monkeypatch.setattr(audit_mac_proxmox, "_collecter_configurations_mac", audit)
    return lancer, transport, audit


@pytest.mark.parametrize(("nom", "arguments", "type_erreur"), [
    ("etat_reseau_local", {"noeud": "pve-exemple"}, "TypeError"),
    ("audit_mac_proxmox", {"delai": 2}, "TypeError"),
    ("audit_mac_proxmox", {"concurrence": 20}, "TypeError"),
    ("inventaire_reseau_noeud_proxmox", {}, "TypeError"),
    ("inventaire_reseau_noeud_proxmox", {"noeud": "pve-exemple", "observer": True}, "TypeError"),
    ("inventaire_reseau_noeud_proxmox", {"noeud": ".."}, "ValueError"),
    ("inventaire_reseau_noeud_proxmox", {"noeud": "pve/exemple"}, "ValueError"),
    ("inventaire_reseau_noeud_proxmox", {"noeud": 3}, "ValueError"),
    ("inventaire_reseau_invite_proxmox", {"observer": True}, "TypeError"),
    ("inventaire_reseau_invite_proxmox", {"vmid": 101, "noeud": "pve-exemple"}, "TypeError"),
    ("inventaire_reseau_invite_proxmox", {"vmid": True}, "ValueError"),
    ("inventaire_reseau_invite_proxmox", {"vmid": "101"}, "ValueError"),
    ("inventaire_reseau_invite_proxmox", {"vmid": 101.0}, "ValueError"),
    ("inventaire_reseau_invite_proxmox", {"vmid": 0}, "ValueError"),
    ("inventaire_reseau_invite_proxmox", {"vmid": 2**53}, "ValueError"),
    ("inventaire_reseau_invite_proxmox", {"vmid": 101, "observer": 1}, "ValueError"),
    ("inventaire_reseau_invite_proxmox", {"vmid": 101, "observer": "true"}, "ValueError"),
])
def test_arguments_refuses_avant_collecte(bornes_collecte, nom, arguments, type_erreur):
    reponse = traiter_requete({"name": nom, "arguments": arguments})
    assert reponse["success"] is False
    assert reponse["error"]["type"] == type_erreur
    for borne in bornes_collecte:
        borne.assert_not_called()


def test_agent_et_pont_recoivent_le_resultat_local_structure(bornes_collecte):
    lancer, transport, audit = bornes_collecte
    lancer.side_effect = None
    lancer.return_value = ([], None)
    requete = {"name": "etat_reseau_local", "arguments": {}}
    pont = traiter_requete(requete)
    assert pont["success"] is True
    assert pont["result"]["statut"] == "complete"
    assert executer_outil({"function": requete}) == pont["result"]
    transport.assert_not_called()
    audit.assert_not_called()


def test_pont_inventaire_noeud_partiel_sans_audit(bornes_collecte):
    _, transport, audit = bornes_collecte
    transport.side_effect = None
    transport.return_value.lire_donnees.side_effect = [
        [{"type": "node", "node": "pve-exemple", "status": "online"}],
        [{"iface": "eno1", "type": "eth", "active": True}, {"iface": "nom/invalide"}],
    ]
    reponse = traiter_requete({
        "name": "inventaire_reseau_noeud_proxmox", "arguments": {"noeud": "pve-exemple"},
    })
    assert reponse["success"] is True
    assert reponse["result"]["statut"] == "partielle"
    assert reponse["result"]["diagnostics"]
    audit.assert_not_called()


@pytest.mark.parametrize("observer", [None, False, True])
def test_invite_observation_uniquement_sur_demande_explicite(bornes_collecte, observer):
    _, transport, audit = bornes_collecte
    transport.side_effect = None
    client = transport.return_value
    client.lire_donnees.side_effect = [
        [{"type": "qemu", "node": "pve-exemple", "vmid": 101, "status": "running"}],
        {"net0": "virtio=02:00:5e:00:53:01"},
        {"result": []},
    ]
    arguments = {"vmid": 101}
    if observer is not None:
        arguments["observer"] = observer
    reponse = traiter_requete({"name": "inventaire_reseau_invite_proxmox", "arguments": arguments})
    appels = [
        call("/api2/json/cluster/resources", methode="GET"),
        call("/api2/json/nodes/pve-exemple/qemu/101/config?current=1", methode="GET"),
    ]
    if observer:
        appels.append(call("/api2/json/nodes/pve-exemple/qemu/101/agent/network-get-interfaces", methode="GET"))
    assert client.lire_donnees.call_args_list == appels
    assert reponse["success"] is True
    assert reponse["result"]["sections"]["observation"]["etat"] == ("connu" if observer else "non_demande")
    audit.assert_not_called()


def test_audit_explicitement_declenche_et_resultat_preserve(bornes_collecte):
    _, transport, audit = bornes_collecte
    audit.side_effect = None
    audit.return_value = _Collecte({
        "recenses": 0, "cibles_non_resolues": 0, "completes": 0,
        "partielles": 0, "indisponibles": 0, "non_tentees": 0, "interrompues": 0,
    }, [], [], "fin_normale")
    reponse = traiter_requete({"name": "audit_mac_proxmox", "arguments": {}})
    assert reponse["success"] is True
    assert reponse["result"]["constat"] == "aucun_doublon_detecte"
    assert reponse["result"]["couverture"] == audit.return_value.couverture
    audit.assert_called_once_with()
    transport.assert_not_called()


def test_erreur_proxmox_assainie_jusqu_au_pont_et_pont_reutilisable(bornes_collecte):
    _, transport, audit = bornes_collecte
    erreur = ErreurProxmox("permissions")
    erreur.args = ("message-brut-fictif",)
    transport.side_effect = erreur
    reponse = traiter_requete({"name": "inventaire_reseau_invite_proxmox", "arguments": {"vmid": 101}})
    assert reponse == {
        "success": False, "error": {"type": "RuntimeError", "message": str(ErreurProxmox("permissions"))},
    }
    assert traiter_requete({"name": "heure_actuelle"})["success"] is True
    audit.assert_not_called()
