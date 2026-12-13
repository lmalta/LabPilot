import json
from unittest.mock import call, patch

import pytest

from labpilot.reseau import reseau_proxmox
from labpilot.proxmox.proxmox_http import ErreurProxmox


NOEUD = "pve-exemple"
MARQUEUR = "contenu-confidentiel-fictif"
INVENTAIRE = "/api2/json/cluster/resources"
RESEAU = f"/api2/json/nodes/{NOEUD}/network"


def noeud(nom=NOEUD, etat="online"):
    return {"type": "node", "node": nom, "status": etat}


@pytest.fixture
def transport():
    with patch.object(reseau_proxmox, "TransportProxmox") as constructeur:
        yield constructeur, constructeur.return_value


def collecte(transport, interfaces):
    transport.lire_donnees.side_effect = [[noeud(), noeud("pve-autre-exemple")], interfaces]
    return reseau_proxmox.inventaire_reseau_noeud_proxmox(NOEUD)


def lignes(resultat, section):
    return {ligne["nom"]: ligne for ligne in resultat["sections"][section]["lignes"]}


def interfaces_nominales():
    return [
        {"iface": "bond-exemple", "type": "bond", "slaves": "physique-exemple ancien-exemple"},
        {"iface": "physique-exemple", "type": "eth", "altnames": ["ancien-exemple"], "active": 1},
        {"iface": "vlan-exemple", "type": "vlan", "vlan-id": "123",
         "vlan-raw-device": "bond-exemple", "cidr": "192.0.2.9/24", "gateway": "192.0.2.1",
         "address6": "2001:0db8::9", "netmask6": "64", "gateway6": "2001:db8::1"},
        {"iface": "bridge-exemple", "type": "bridge", "bridge_ports": "bond-exemple masque-exemple",
         "active": None, "comments": MARQUEUR, "post-up": MARQUEUR},
        {"iface": "virtuelle-exemple", "type": "OVSIntPort", "ovs_tag": "120", "active": 1},
        {"iface": "vlan-nom-seul"},
        {"iface": "bridge-sans-port", "type": "OVSBridge", "ovs_ports": "none"},
        {"iface": "bond-ovs-exemple", "type": "OVSBond", "ovs_bonds": "physique-exemple"},
        {"iface": "adresse-ancienne", "type": "alias", "address": "198.51.100.10",
         "netmask": "255.255.255.0"},
    ]


def test_inventaire_nominal_du_seul_noeud_et_selection_des_champs(transport):
    constructeur, client = transport
    resultat = collecte(client, interfaces_nominales())
    constructeur.assert_called_once()
    assert client.lire_donnees.call_args_list == [call(INVENTAIRE, methode="GET"), call(RESEAU, methode="GET")]
    assert resultat["cible"] == {"type": "noeud_proxmox", "noeud": NOEUD}
    assert resultat["statut"] == "complete"
    sections = resultat["sections"]
    assert sections["configuration"]["nature"] == "declaree"
    assert sections["activite"]["nature"] == "observee"
    config = lignes(resultat, "configuration")
    activite = lignes(resultat, "activite")
    assert config["physique-exemple"]["type"]["valeur"] == "physique"
    assert config["virtuelle-exemple"]["type"]["valeur"] == "virtuelle"
    assert config["vlan-nom-seul"]["type"] == {"etat": "inconnu", "valeur": None}
    assert config["physique-exemple"]["ports"]["etat"] == "non_applicable"
    assert config["vlan-exemple"]["vlan"]["valeur"] == 123
    assert config["virtuelle-exemple"]["vlan"]["valeur"] == 120
    assert config["bridge-sans-port"]["ports"] == {"etat": "connu", "valeur": []}
    assert config["bond-ovs-exemple"]["membres"]["valeur"] == ["physique-exemple"]
    adresses = config["vlan-exemple"]["adresses"]["valeur"]
    assert [(a["adresse"], a["prefixe"]) for a in adresses] == [("192.0.2.9", 24), ("2001:db8::9", 64)]
    assert config["adresse-ancienne"]["adresses"]["valeur"][0]["prefixe"] == 24
    assert config["vlan-exemple"]["passerelles"]["valeur"] == ["192.0.2.1", "2001:db8::1"]
    assert config["vlan-exemple"]["relations"]["valeur"] == [
        {"type": "parent", "cible": "bond-exemple", "etat": "resolue", "source": "proxmox_noeud"},
    ]
    assert config["bridge-exemple"]["relations"]["valeur"] == [
        {"type": "port", "cible": "bond-exemple", "etat": "resolue", "source": "proxmox_noeud"},
        {"type": "port", "cible": "masque-exemple", "etat": "non_resolue", "source": "proxmox_noeud"},
    ]
    assert config["bond-exemple"]["relations"]["valeur"] == [
        {"type": "membre", "cible": "physique-exemple", "etat": "resolue",
         "source": "proxmox_noeud"},
    ]
    assert activite["physique-exemple"]["actif"]["valeur"] is True
    assert activite["virtuelle-exemple"]["actif"]["valeur"] is True
    assert activite["vlan-exemple"]["actif"]["etat"] == "inconnu"
    assert activite["bridge-exemple"]["actif"] == {"etat": "inconnu", "valeur": None}
    assert activite["bond-exemple"]["actif"]["etat"] == "inconnu"
    assert MARQUEUR not in json.dumps(resultat, allow_nan=False)
    assert "active" not in config["physique-exemple"]


@pytest.mark.parametrize("valeur", ["../pve", "..", "pve%2fexemple", "pve/exemple", "", True, None, "équipement"])
def test_nom_invalide_refuse_avant_toute_initialisation(transport, valeur):
    constructeur, _ = transport
    with pytest.raises(ValueError, match="Identifiant réseau invalide"):
        reseau_proxmox.inventaire_reseau_noeud_proxmox(valeur)
    constructeur.assert_not_called()


@pytest.mark.parametrize(("ressources", "message"), [
    ([noeud("pve-autre-exemple")], "inventaire Proxmox visible"),
    ([{"type": "qemu", "node": NOEUD}], "inventaire Proxmox visible"),
    ([noeud(etat="offline")], "hors ligne"),
])
def test_cible_non_disponible_sans_requete_reseau(transport, ressources, message):
    _, client = transport
    client.lire_donnees.return_value = ressources
    with pytest.raises(RuntimeError, match=message):
        reseau_proxmox.inventaire_reseau_noeud_proxmox(NOEUD)
    client.lire_donnees.assert_called_once_with(INVENTAIRE, methode="GET")


@pytest.mark.parametrize("ressources", [{}, [False], [noeud(), noeud()]])
def test_inventaire_invalide_ne_declenche_pas_de_route_reseau(transport, ressources):
    _, client = transport
    client.lire_donnees.return_value = ressources
    resultat = reseau_proxmox.inventaire_reseau_noeud_proxmox(NOEUD)
    assert resultat["statut"] == "indisponible"
    assert {d["code"] for d in resultat["diagnostics"]} == {"structure_invalide"}
    client.lire_donnees.assert_called_once_with(INVENTAIRE, methode="GET")


def test_doublons_et_alias_ambigus_ne_sont_pas_resolus(transport):
    _, client = transport
    interfaces = [
        {"iface": "bridge-exemple", "type": "bridge",
         "bridge_ports": "double-exemple alias-exemple valide-exemple incoherente"},
        {"iface": "double-exemple", "active": False},
        {"iface": "double-exemple", "active": True},
        {"iface": "physique-exemple", "type": "eth", "altnames": ["alias-exemple", "valide-exemple"]},
        {"iface": "autre-exemple", "type": "eth", "altnames": ["alias-exemple"]},
        {"iface": "incoherente", "type": "eth", "gateway": MARQUEUR, "active": True},
    ]
    resultat = collecte(client, interfaces)
    assert resultat == collecte(client, interfaces[::-1])
    assert resultat["statut"] == "partielle"
    assert resultat["sections"]["configuration"]["nombre_rejets"] == 3
    assert resultat["sections"]["activite"]["nombre_rejets"] == 2
    configuration = lignes(resultat, "configuration")
    assert "double-exemple" not in configuration
    assert "incoherente" in lignes(resultat, "activite")
    relations = configuration["bridge-exemple"]["relations"]["valeur"]
    assert {ligne["cible"]: ligne["etat"] for ligne in relations} == {
        "double-exemple": "non_resolue", "alias-exemple": "non_resolue",
        "physique-exemple": "resolue", "incoherente": "non_resolue",
    }
    assert MARQUEUR not in json.dumps(resultat)


def test_donnees_partielles_et_rejet_integral_par_section(transport):
    _, client = transport
    resultat = collecte(client, [
        {"iface": "bridge-exemple", "type": "bridge", "active": MARQUEUR},
        {"iface": "../" + MARQUEUR, "active": True},
    ])
    assert resultat["statut"] == "partielle"
    assert resultat["sections"]["configuration"]["nombre_rejets"] == 1
    assert resultat["sections"]["activite"]["nombre_rejets"] == 2
    assert resultat["sections"]["activite"]["lignes"] is None
    assert resultat["sections"]["activite"]["etat"] == "indisponible"
    assert MARQUEUR not in json.dumps(resultat)
    resultat = collecte(client, [None, {"iface": "///"}])
    assert resultat["statut"] == "indisponible"
    assert all(section["lignes"] is None for section in resultat["sections"].values())
    resultat = collecte(client, [])
    assert resultat["statut"] == "complete"
    assert all(section["lignes"] == [] for section in resultat["sections"].values())


@pytest.mark.parametrize("champ", [
    {"vlan-id": " 123"},
    {"vlan-id": "+123"},
    {"ovs_tag": "1.5"},
    {"bridge-access": True},
    {"vlan-id": 123, "ovs_tag": 124},
    {"cidr": "2001:db8::1/64"},
    {"cidr": "192.0.2.1"},
    {"gateway6": "192.0.2.1"},
    {"bridge_ports": "eth-exemple\n" + MARQUEUR},
])
def test_champs_invalides_n_affectent_pas_l_activite(transport, champ):
    _, client = transport
    resultat = collecte(client, [{"iface": "bridge-exemple", "active": False, **champ}])
    assert resultat["statut"] == "partielle"
    assert resultat["sections"]["configuration"]["nombre_rejets"] == 1
    assert lignes(resultat, "activite")["bridge-exemple"]["actif"]["valeur"] is False
    assert MARQUEUR not in json.dumps(resultat)


@pytest.mark.parametrize("code", [
    "configuration_absente", "ca_absente", "tls", "authentification", "permissions",
    "http", "delai_depasse", "json_invalide", "redirection", "connexion",
])
def test_erreur_transport_restitue_le_code_sans_message_brut(transport, code):
    constructeur, client = transport
    erreur = ErreurProxmox(code)
    erreur.args = (MARQUEUR,)
    if code in ("configuration_absente", "ca_absente"):
        constructeur.side_effect = erreur
    else:
        client.lire_donnees.side_effect = [[noeud()], erreur]
    resultat = reseau_proxmox.inventaire_reseau_noeud_proxmox(NOEUD)
    assert resultat["statut"] == "indisponible"
    assert resultat["diagnostics"] == [
        {"section": "configuration", "source": "proxmox_noeud", "code": code},
        {"section": "activite", "source": "proxmox_noeud", "code": code},
    ]
    assert MARQUEUR not in json.dumps(resultat)
    if constructeur.side_effect:
        client.lire_donnees.assert_not_called()
    else:
        assert client.lire_donnees.call_args_list == [call(INVENTAIRE, methode="GET"), call(RESEAU, methode="GET")]


def test_reponse_reseau_de_structure_inattendue(transport):
    _, client = transport
    resultat = collecte(client, {"comments": MARQUEUR})
    assert resultat["statut"] == "indisponible"
    assert {d["code"] for d in resultat["diagnostics"]} == {"structure_invalide"}
    assert MARQUEUR not in json.dumps(resultat)


def test_alias_valide_dans_liste_partiellement_invalide_reste_ambigu(transport):
    _, client = transport
    interfaces = [
        {"iface": "bridge-exemple", "type": "bridge", "bridge_ports": "port-exemple seulement-exemple"},
        {"iface": "eno1", "altnames": ["port-exemple"]},
        {"iface": "eno2", "altnames": ["port-exemple", "seulement-exemple", "alias/" + MARQUEUR], "active": 1},
    ]
    resultat = collecte(client, interfaces)
    assert collecte(client, interfaces[::-1]) == resultat
    configuration = lignes(resultat, "configuration")
    assert "eno2" not in configuration
    assert lignes(resultat, "activite")["eno2"]["actif"]["valeur"] is True
    assert configuration["bridge-exemple"]["relations"]["valeur"] == [
        {"type": "port", "cible": "port-exemple", "etat": "non_resolue", "source": "proxmox_noeud"},
        {"type": "port", "cible": "seulement-exemple", "etat": "non_resolue", "source": "proxmox_noeud"},
    ]
    assert resultat["sections"]["configuration"]["nombre_rejets"] == 1
    assert MARQUEUR not in json.dumps(resultat)


@pytest.mark.parametrize(("champs", "nombre_rejets", "adresses"), [
    ({}, 0, None),
    ({"address": "192.0.2.9"}, 1, None),
    ({"address6": "2001:db8::9"}, 1, None),
    ({"netmask6": "64"}, 1, None),
    ({"address": "192.0.2.9", "address6": "2001:db8::9"}, 2, None),
    ({"address": "192.0.2.9", "cidr6": "2001:db8::9/64"}, 1, ["2001:db8::9"]),
    ({"cidr": "192.0.2.9/24", "address6": "2001:db8::9"}, 1, ["192.0.2.9"]),
    ({"address": "192.0.2.9", "cidr": "192.0.2.9/32"}, 0, ["192.0.2.9"]),
    ({"address6": "2001:db8::9", "netmask6": "64 "}, 1, None),
    ({"address6": "2001:db8::9", "netmask6": 64}, 0, ["2001:db8::9"]),
])
def test_adresses_incompletes_signalees_sans_perdre_autre_famille(transport, champs, nombre_rejets, adresses):
    _, client = transport
    resultat = collecte(client, [{"iface": "eth-exemple", "type": "eth", **champs}])
    section = resultat["sections"]["configuration"]
    assert section["nombre_rejets"] == nombre_rejets
    assert resultat["statut"] == ("partielle" if nombre_rejets else "complete")
    champ = section["lignes"][0]["adresses"]
    if adresses is None:
        assert champ == {"etat": "indisponible" if nombre_rejets else "inconnu", "valeur": None}
    else:
        assert [adresse["adresse"] for adresse in champ["valeur"]] == adresses
    if nombre_rejets:
        assert resultat["diagnostics"] == [
            {"section": "configuration", "source": "proxmox_noeud",
             "code": "lignes_rejetees", "nombre": nombre_rejets},
        ]


@pytest.mark.parametrize(("champ", "type_iface", "vlan"), [
    ("vlan-id", "vlan", "123"),
    ("ovs_tag", "OVSIntPort", "123"),
    ("bridge-access", "eth", "123"),
    ("bridge-access", "eth", 123),
])
def test_vlan_proxmox_normalise_avant_projection(transport, champ, type_iface, vlan):
    _, client = transport
    resultat = collecte(client, [{"iface": "exemple", "type": type_iface, champ: vlan}])
    assert lignes(resultat, "configuration")["exemple"]["vlan"] == {"etat": "connu", "valeur": 123}


def invite(type_invite="qemu", vmid=101, nom_noeud=NOEUD, etat="running"):
    return {"type": type_invite, "vmid": vmid, "node": nom_noeud, "status": etat}


def chemin_invite(type_invite, vmid=101):
    return f"/api2/json/nodes/{NOEUD}/{type_invite}/{vmid}/config?current=1"


def collecte_invite(client, configuration, type_invite="qemu", etat="running"):
    client.lire_donnees.reset_mock()
    client.lire_donnees.side_effect = [
        [noeud(), invite(type_invite, etat=etat), invite("lxc", 102, "pve-autre-exemple")],
        configuration,
    ]
    return reseau_proxmox.inventaire_reseau_invite_proxmox(101)


def interfaces_invite(resultat):
    return {ligne["cle"]: ligne for ligne in resultat["sections"]["configuration"]["lignes"]}


def verifier_configuration_seule(resultat, client, type_invite):
    assert client.lire_donnees.call_args_list == [
        call(INVENTAIRE, methode="GET"), call(chemin_invite(type_invite), methode="GET"),
    ]
    assert resultat["cible"] == {"type": type_invite, "noeud": NOEUD, "vmid": 101}
    assert resultat["sections"]["configuration"]["nature"] == "declaree"
    assert resultat["sections"]["observation"]["etat"] == "non_demande"
    assert resultat["sections"]["observation"]["lignes"] is None
    assert resultat["correspondances"]["etat"] == "absence_observation"
    assert resultat["correspondances"]["lignes"] is None


def test_qemu_arretee_configuration_nominale_et_deterministe(transport):
    _, client = transport
    config = {
        "net1": "model=e1000e,firewall=1",
        "net0": "trunks=130-132;128,virtio=02:00:00:00:01:AB,bridge=vmbr-exemple,tag=120",
        "net2": "virtio,macaddr=02:00:00:00:02:CD",
        "description": MARQUEUR,
        "cipassword": MARQUEUR,
        "ipconfig0": "ip=192.0.2.10/24",
        "pending": {"net0": MARQUEUR},
    }
    resultat = collecte_invite(client, config, etat="stopped")
    verifier_configuration_seule(resultat, client, "qemu")
    assert resultat["statut"] == "complete"
    lignes_invite = interfaces_invite(resultat)
    assert list(lignes_invite) == ["net0", "net1", "net2"]
    net0 = lignes_invite["net0"]
    assert net0["bridge"]["valeur"] == "vmbr-exemple"
    assert net0["mac"]["valeur"] == "02:00:00:00:01:ab"
    assert net0["vlan"]["valeur"] == 120
    assert net0["trunk"]["valeur"] == [128, 130, 131, 132]
    assert net0["adresses"]["valeur"][0]["adresse"] == "192.0.2.10"
    assert net0["mode_ipv4"]["valeur"] == "statique"
    assert net0["source_configuration_ip"]["valeur"] == "cloud_init"
    assert "model" not in net0
    assert net0["modele"] == {"etat": "connu", "valeur": "virtio"}
    assert net0["type_interface"] == {"etat": "non_applicable", "valeur": None}
    assert net0["passerelles"] == {"etat": "inconnu", "valeur": None}
    assert lignes_invite["net1"]["modele"]["valeur"] == "e1000e"
    assert lignes_invite["net1"]["mac"] == {"etat": "inconnu", "valeur": None}
    assert lignes_invite["net2"]["mac"]["valeur"] == "02:00:00:00:02:cd"
    assert MARQUEUR not in json.dumps(resultat)
    config["net0"] = ",".join(reversed(config["net0"].split(",")))
    assert collecte_invite(client, dict(reversed(list(config.items())))) == resultat


def test_lxc_adresses_declarees_statiques_et_modes_dynamiques(transport):
    _, client = transport
    config = {
        "net0": ("name=eth-exemple,bridge=vmbr-exemple,type=veth,hwaddr=02:00:00:00:01:AB,"
                 "ip=192.0.2.20/24,gw=192.0.2.1,ip6=2001:0db8::20/64,gw6=2001:0db8::1,tag=120,trunks=122;121"),
        "net1": "name=eth-dynamique,ip=dhcp,ip6=auto",
        "net2": "type=veth,name=eth-manuel,ip=manual,ip6=dhcp",
        "net3": "name=eth-sans-ip,propriete_future=" + MARQUEUR,
        "lxc": MARQUEUR,
    }
    resultat = collecte_invite(client, config, "lxc", etat="stopped")
    verifier_configuration_seule(resultat, client, "lxc")
    assert resultat["statut"] == "complete"
    net0, net1, net2, net3 = interfaces_invite(resultat).values()
    assert net0["nom"]["valeur"] == "eth-exemple"
    assert net0["mac"]["valeur"] == "02:00:00:00:01:ab"
    assert net0["trunk"]["valeur"] == [121, 122]
    assert [(a["adresse"], a["prefixe"]) for a in net0["adresses"]["valeur"]] == [
        ("192.0.2.20", 24), ("2001:db8::20", 64),
    ]
    assert net0["mode_ipv4"]["valeur"] == net0["mode_ipv6"]["valeur"] == "statique"
    assert net1["mode_ipv4"]["valeur"] == "dhcp"
    assert net1["mode_ipv6"]["valeur"] == "auto"
    assert net1["adresses"]["valeur"] is None
    assert net2["mode_ipv4"]["valeur"] == "manuel"
    assert net2["mode_ipv6"]["valeur"] == "dhcp"
    assert net3["mode_ipv4"]["etat"] == "inconnu"
    assert net0["modele"] == {"etat": "non_applicable", "valeur": None}
    assert net0["source_configuration_ip"]["valeur"] == "configuration_lxc"
    assert net0["type_interface"] == {"etat": "connu", "valeur": "veth"}
    assert net0["passerelles"] == {"etat": "connu", "valeur": ["192.0.2.1", "2001:db8::1"]}
    assert net1["type_interface"] == net1["passerelles"] == {"etat": "inconnu", "valeur": None}
    assert net2["type_interface"]["valeur"] == "veth"
    texte = json.dumps(resultat)
    assert all(interdit not in texte for interdit in (MARQUEUR, "propriete_future", "2001:0db8::1"))
    config["net0"] = ",".join(reversed(config["net0"].split(",")))
    assert collecte_invite(client, dict(reversed(list(config.items()))), "lxc") == resultat


@pytest.mark.parametrize("arguments", [
    {"vmid": True}, {"vmid": "101"}, {"vmid": 101.0}, {"vmid": 0},
    {"vmid": -1}, {"vmid": 2**53}, {"vmid": 101, "observer": "true"},
])
def test_invite_arguments_invalides_avant_connexion(transport, arguments):
    constructeur, _ = transport
    with pytest.raises(ValueError):
        reseau_proxmox.inventaire_reseau_invite_proxmox(**arguments)
    constructeur.assert_not_called()


@pytest.mark.parametrize(("ressources", "message"), [
    ([invite(vmid=102)], "inventaire Proxmox visible"),
    ([invite(), invite("lxc", nom_noeud="pve-autre-exemple")], "VMID demandé est ambigu"),
    ([invite(), invite(vmid="101")], "VMID demandé est ambigu"),
    ([invite("type-" + MARQUEUR)], "type de machine Proxmox"),
    ([invite(nom_noeud="../" + MARQUEUR)], "Identifiant réseau invalide"),
    ([invite(vmid=101.0)], "Entier réseau hors limites"),
    ({"configuration": MARQUEUR}, "structure invalide"),
])
def test_invite_cible_non_resolue_ne_declenche_pas_de_route_config(transport, ressources, message):
    _, client = transport
    client.lire_donnees.return_value = ressources
    with pytest.raises((ValueError, RuntimeError), match=message) as erreur:
        reseau_proxmox.inventaire_reseau_invite_proxmox(101)
    assert MARQUEUR not in str(erreur.value)
    client.lire_donnees.assert_called_once_with(INVENTAIRE, methode="GET")


@pytest.mark.parametrize(("type_invite", "invalide"), [
    ("qemu", "virtio=" + MARQUEUR),
    ("qemu", "virtio=02:00:00:00:00:01,macaddr=02:00:00:00:00:02"),
    ("qemu", "virtio=02:00:00:00:00:01,model=e1000"),
    ("qemu", "virtio,tag=4095"),
    ("qemu", "virtio,trunks=0;7"),
    ("qemu", "virtio,trunks=130-129"),
    ("qemu", "virtio,bridge=vmbr-exemple,bridge=autre"),
    ("qemu", "virtio,comment=" + MARQUEUR + "\n"),
    ("qemu", "model=futur-" + MARQUEUR),
    ("lxc", "name=eth-exemple,type=" + MARQUEUR),
    ("lxc", "name=eth-exemple,ip=2001:db8::1/64"),
    ("lxc", "name=eth-exemple,ip6=2001:db8::1"),
    ("lxc", "name=eth-exemple,ip6=2001:db8::1/129"),
    ("lxc", "name=eth-exemple,ip=auto"),
    ("lxc", "name=eth-exemple,gw6=192.0.2.1"),
    ("lxc", "name=eth-exemple,gw=2001:db8::1"),
    ("lxc", "name=eth-exemple,gw=" + MARQUEUR),
    ("lxc", "name=eth-exemple,gw6=2001:db8::1/64"),
    ("lxc", "name=eth-exemple,trunks=130-132"),
    ("lxc", "name=eth-exemple,ip=dhcp,ip=manual"),
    ("lxc", None),
])
def test_invite_interface_invalide_isolee_sans_echo(transport, type_invite, invalide):
    _, client = transport
    valide = "virtio" if type_invite == "qemu" else "name=eth-exemple"
    resultat = collecte_invite(client, {"net0": invalide, "net1": valide}, type_invite)
    assert resultat["statut"] == "partielle"
    assert list(interfaces_invite(resultat)) == ["net1"]
    assert resultat["sections"]["configuration"]["nombre_rejets"] == 1
    assert resultat["diagnostics"] == [
        {"section": "configuration", "source": "proxmox_config_courante",
         "code": "lignes_rejetees", "nombre": 1},
    ]
    assert MARQUEUR not in json.dumps(resultat)


def test_invite_configuration_vide_distincte_du_rejet_integral(transport):
    _, client = transport
    resultat = collecte_invite(client, {"description": MARQUEUR}, "lxc")
    assert resultat["statut"] == "complete"
    assert resultat["sections"]["configuration"]["lignes"] == []
    resultat = collecte_invite(client, {"net0": MARQUEUR}, "lxc")
    assert resultat["statut"] == "indisponible"
    assert resultat["sections"]["configuration"]["lignes"] is None
    assert resultat["sections"]["configuration"]["nombre_rejets"] == 1


@pytest.mark.parametrize("code", ["permissions", "tls", "delai_depasse", "json_invalide", "http"])
def test_invite_erreur_config_diagnostic_avec_cible_sans_donnees_brutes(transport, code):
    _, client = transport
    erreur = ErreurProxmox(code)
    erreur.args = (MARQUEUR,)
    resultat = collecte_invite(client, erreur)
    verifier_configuration_seule(resultat, client, "qemu")
    assert resultat["statut"] == "indisponible"
    assert resultat["diagnostics"] == [
        {"section": "configuration", "source": "proxmox_config_courante", "code": code},
    ]
    assert MARQUEUR not in json.dumps(resultat)


def test_invite_erreur_inventaire_sans_cible_est_assainie(transport):
    _, client = transport
    erreur = ErreurProxmox("authentification")
    erreur.args = (MARQUEUR,)
    client.lire_donnees.side_effect = erreur
    with pytest.raises(RuntimeError, match="Authentification Proxmox refusée") as resultat:
        reseau_proxmox.inventaire_reseau_invite_proxmox(101)
    assert resultat.value.__context__ is None
    assert MARQUEUR not in str(resultat.value)
    client.lire_donnees.assert_called_once_with(INVENTAIRE, methode="GET")


def test_invite_structure_config_invalide(transport):
    _, client = transport
    resultat = collecte_invite(client, [MARQUEUR])
    assert resultat["statut"] == "indisponible"
    assert resultat["diagnostics"][0]["code"] == "structure_invalide"
    assert MARQUEUR not in json.dumps(resultat)


def test_modele_qemu_absent_ni_invente_ni_deduit(transport):
    _, client = transport
    resultat = collecte_invite(client, {"net0": "macaddr=02:00:00:00:00:01,bridge=vmbr-exemple"})
    assert resultat["statut"] == "complete"
    assert interfaces_invite(resultat)["net0"]["modele"] == {"etat": "inconnu", "valeur": None}


@pytest.mark.parametrize(("configuration", "passerelle"), [
    ("name=eth-exemple,gw=192.0.2.1", "192.0.2.1"),
    ("name=eth-exemple,gw6=2001:0db8::1", "2001:db8::1"),
])
def test_invite_une_seule_passerelle_declaree_sans_invention(transport, configuration, passerelle):
    _, client = transport
    resultat = collecte_invite(client, {"net0": configuration}, "lxc")
    assert interfaces_invite(resultat)["net0"]["passerelles"] == {
        "etat": "connu", "valeur": [passerelle],
    }


def test_qemu_sans_cloud_init_ou_declared_vide_sans_defaut(transport):
    _, client = transport
    config = {"net0": "virtio", "net2": "virtio", "ipconfig2": ""}
    resultat = collecte_invite(client, config)
    verifier_configuration_seule(resultat, client, "qemu")
    assert resultat["statut"] == "complete"
    sans, vide = interfaces_invite(resultat).values()
    for champ in ("mode_ipv4", "mode_ipv6", "adresses", "passerelles"):
        assert sans[champ] == vide[champ] == {"etat": "inconnu", "valeur": None}
    assert sans["source_configuration_ip"] == {"etat": "inconnu", "valeur": None}
    assert vide["source_configuration_ip"]["valeur"] == "cloud_init"


def test_cloud_init_double_pile_et_indices_non_consecutifs(transport):
    _, client = transport
    config = {
        "net0": "virtio=02:00:00:00:00:01,bridge=vmbr-exemple",
        "net5": "virtio=02:00:00:00:00:02,tag=120",
        "net9": "virtio",
        "ipconfig5": "gw6=2001:0db8::1,ip6=2001:0db8::10/64,gw=192.0.2.1,ip=192.0.2.10/24",
        "ipconfig9": "ip=dhcp,ip6=auto",
        "ipconfig0": "ip6=2001:db8::20/64",
        "cicustom": "network=stockage-exemple:snippets/" + MARQUEUR,
        "cipassword": MARQUEUR,
        "ciuser": MARQUEUR,
        "sshkeys": MARQUEUR,
    }
    resultat = collecte_invite(client, config)
    verifier_configuration_seule(resultat, client, "qemu")
    assert resultat["statut"] == "partielle"
    assert resultat["diagnostics"] == [
        {"section": "configuration", "source": "proxmox_config_courante",
         "code": "cloud_init_reseau_personnalise"},
    ]
    assert resultat["sections"]["configuration"]["nombre_rejets"] == 0
    cartes = interfaces_invite(resultat)
    assert cartes["net0"]["mode_ipv4"]["etat"] == "inconnu"
    assert cartes["net0"]["mode_ipv6"]["valeur"] == "statique"
    assert cartes["net0"]["adresses"]["valeur"][0]["adresse"] == "2001:db8::20"
    assert cartes["net5"]["mac"]["valeur"] == "02:00:00:00:00:02"
    assert cartes["net5"]["vlan"]["valeur"] == 120
    assert cartes["net5"]["source_configuration_ip"]["valeur"] == "cloud_init"
    assert [a["adresse"] for a in cartes["net5"]["adresses"]["valeur"]] == [
        "192.0.2.10", "2001:db8::10",
    ]
    assert cartes["net5"]["passerelles"]["valeur"] == ["192.0.2.1", "2001:db8::1"]
    assert cartes["net9"]["mode_ipv4"]["valeur"] == "dhcp"
    assert cartes["net9"]["mode_ipv6"]["valeur"] == "auto"
    assert cartes["net9"]["adresses"]["etat"] == "inconnu"
    assert MARQUEUR not in json.dumps(resultat)
    config["ipconfig5"] = ",".join(reversed(config["ipconfig5"].split(",")))
    config.pop("cicustom")
    sans_personnalisation = collecte_invite(client, dict(reversed(list(config.items()))))
    assert sans_personnalisation["statut"] == "complete"
    assert sans_personnalisation["diagnostics"] == []
    assert interfaces_invite(sans_personnalisation) == cartes


@pytest.mark.parametrize(("champs", "rejets"), [
    ({"ipconfig7": "ip=dhcp"}, 1),
    ({"ipconfig-1": "ip=dhcp"}, 1),
    ({"ipconfig00": "ip=dhcp"}, 1),
    ({"ipconfig0": "ip=dhcp", "ipconfig00": "ip=manual"}, 2),
    ({"ipconfig0": "ip=dhcp", "net00": "e1000"}, 2),
])
def test_cloud_init_indice_non_associe_sans_creer_de_carte(transport, champs, rejets):
    _, client = transport
    resultat = collecte_invite(client, {"net0": "virtio", **champs})
    assert resultat["statut"] == "partielle"
    assert list(interfaces_invite(resultat)) == ["net0"]
    assert interfaces_invite(resultat)["net0"]["mode_ipv4"]["valeur"] is None
    assert resultat["diagnostics"][0]["nombre"] == rejets


@pytest.mark.parametrize("ipconfig", [
    "ip=192.0.2.10/24,ip=dhcp",
    "ip=dhcp,gw=192.0.2.1",
    "ip6=auto,gw6=2001:db8::1",
    "gw=192.0.2.1",
    "ip=auto",
    "ip=192.0.2.10/7",
    "ip=2001:db8::1/64",
    "ip6=2001:db8::1/129",
    "ip=" + MARQUEUR,
    "propriete_future=" + MARQUEUR,
    None,
])
def test_cloud_init_invalide_preserve_la_configuration_de_la_carte(transport, ipconfig):
    _, client = transport
    resultat = collecte_invite(client, {
        "net0": "virtio=02:00:00:00:00:01,bridge=vmbr-exemple,tag=20",
        "ipconfig0": ipconfig,
    })
    verifier_configuration_seule(resultat, client, "qemu")
    assert resultat["statut"] == "partielle"
    assert resultat["diagnostics"][0]["nombre"] == 1
    carte = interfaces_invite(resultat)["net0"]
    assert carte["mac"]["valeur"] == "02:00:00:00:00:01"
    assert carte["bridge"]["valeur"] == "vmbr-exemple"
    assert carte["vlan"]["valeur"] == 20
    assert carte["source_configuration_ip"]["valeur"] == "cloud_init"
    assert carte["passerelles"]["valeur"] is None
    assert MARQUEUR not in json.dumps(resultat)


def test_cloud_init_preserve_adresses_valides_apres_rejet_de_passerelle(transport):
    _, client = transport
    resultat = collecte_invite(client, {
        "net0": "virtio",
        "ipconfig0": "ip=192.0.2.10/24,gw=2001:db8::1,ip6=2001:db8::10/64,gw6=2001:db8::1",
        "net1": "virtio",
        "ipconfig1": "ip=" + MARQUEUR + ",ip6=manual",
    })
    cartes = interfaces_invite(resultat)
    assert resultat["statut"] == "partielle"
    assert resultat["diagnostics"][0]["nombre"] == 2
    assert cartes["net0"]["mode_ipv4"]["valeur"] == "statique"
    assert len(cartes["net0"]["adresses"]["valeur"]) == 2
    assert cartes["net0"]["passerelles"]["valeur"] == ["2001:db8::1"]
    assert cartes["net1"]["mode_ipv4"]["etat"] == "indisponible"
    assert cartes["net1"]["mode_ipv6"]["valeur"] == "manuel"
    assert MARQUEUR not in json.dumps(resultat)


def test_lxc_ignore_ipconfig_qemu_sans_modifier_provenance(transport):
    _, client = transport
    resultat = collecte_invite(client, {
        "net0": "name=eth-exemple,ip=dhcp", "ipconfig0": "ip=192.0.2.10/24",
    }, "lxc")
    carte = interfaces_invite(resultat)["net0"]
    assert resultat["statut"] == "complete"
    assert carte["source_configuration_ip"]["valeur"] == "configuration_lxc"
    assert carte["mode_ipv4"]["valeur"] == "dhcp"
    assert carte["adresses"]["valeur"] is None


def reference_cicustom(cle):
    return f"{cle}=stockage-exemple:snippets/{cle}-{MARQUEUR}.yaml"


@pytest.mark.parametrize("cles", [
    (), ("user",), ("meta",), ("vendor",), ("user", "meta", "vendor"),
    ("network",), ("network", "user"), ("network", "meta"), ("network", "vendor"),
    ("network", "user", "meta", "vendor"),
])
def test_cicustom_seule_la_personnalisation_reseau_valide_degrade(transport, cles):
    _, client = transport
    config = {"net0": "virtio=02:00:00:00:00:01,tag=120", "ipconfig0": "ip=dhcp"}
    if cles:
        config["cicustom"] = ",".join(map(reference_cicustom, cles))
    resultat = collecte_invite(client, config)
    verifier_configuration_seule(resultat, client, "qemu")
    diagnostics = [
        {"section": "configuration", "source": "proxmox_config_courante",
         "code": "cloud_init_reseau_personnalise"},
    ] if "network" in cles else []
    assert resultat["diagnostics"] == diagnostics
    assert resultat["statut"] == ("partielle" if diagnostics else "complete")
    assert resultat["sections"]["configuration"]["nombre_rejets"] == 0
    carte = interfaces_invite(resultat)["net0"]
    assert carte["mac"]["valeur"] == "02:00:00:00:00:01"
    assert carte["vlan"]["valeur"] == 120
    assert carte["mode_ipv4"]["valeur"] == "dhcp"
    assert all(texte not in json.dumps(resultat) for texte in (MARQUEUR, "stockage-exemple", "snippets/"))
    if cles:
        config["cicustom"] = ",".join(map(reference_cicustom, cles[::-1]))
        assert collecte_invite(client, config) == resultat


@pytest.mark.parametrize("cicustom", [
    None,
    42,
    reference_cicustom("network") + "," + reference_cicustom("network"),
    reference_cicustom("user") + "," + reference_cicustom("user"),
    reference_cicustom("network") + "," + reference_cicustom("autre"),
    "network=",
    "network",
    "network=" + MARQUEUR,
    "network=stockage-exemple:iso/" + MARQUEUR,
    "network=stockage-exemple:snippets/../" + MARQUEUR,
    "network=stockage-exemple:snippets/" + MARQUEUR + "\n",
])
def test_cicustom_invalide_conserve_netn_et_ipconfign(transport, cicustom):
    _, client = transport
    resultat = collecte_invite(client, {
        "net0": "virtio,bridge=vmbr-exemple", "ipconfig0": "ip=192.0.2.10/24",
        "cicustom": cicustom,
    })
    verifier_configuration_seule(resultat, client, "qemu")
    assert resultat["statut"] == "partielle"
    assert resultat["sections"]["configuration"]["nombre_rejets"] == 0
    assert resultat["diagnostics"] == [
        {"section": "configuration", "source": "proxmox_config_courante",
         "code": "cloud_init_personnalisation_invalide"},
    ]
    carte = interfaces_invite(resultat)["net0"]
    assert carte["bridge"]["valeur"] == "vmbr-exemple"
    assert carte["adresses"]["valeur"][0]["adresse"] == "192.0.2.10"
    assert MARQUEUR not in json.dumps(resultat)


def test_cicustom_network_sans_ipconfig_preserve_la_carte(transport):
    _, client = transport
    resultat = collecte_invite(client, {"net0": "virtio", "cicustom": reference_cicustom("network")})
    verifier_configuration_seule(resultat, client, "qemu")
    assert resultat["statut"] == "partielle"
    assert resultat["sections"]["configuration"]["nombre_rejets"] == 0
    assert resultat["diagnostics"][0]["code"] == "cloud_init_reseau_personnalise"
    carte = interfaces_invite(resultat)["net0"]
    assert carte["modele"]["valeur"] == "virtio"
    assert carte["adresses"] == {"etat": "inconnu", "valeur": None}


def test_cicustom_ignore_pour_lxc(transport):
    _, client = transport
    config = {"net0": "name=eth-exemple,ip=dhcp"}
    attendu = collecte_invite(client, config, "lxc")
    assert collecte_invite(client, {**config, "cicustom": reference_cicustom("network")}, "lxc") == attendu


def collecte_observation(client, configuration, observation, type_invite="qemu", etat="running"):
    client.lire_donnees.reset_mock()
    client.lire_donnees.side_effect = [[invite(type_invite, etat=etat)], configuration, observation]
    resultat = reseau_proxmox.inventaire_reseau_invite_proxmox(101, observer=True)
    appels = [call(INVENTAIRE, methode="GET"), call(chemin_invite(type_invite), methode="GET")]
    if etat == "running":
        suffixe = "agent/network-get-interfaces" if type_invite == "qemu" else "interfaces"
        appels.append(call(f"/api2/json/nodes/{NOEUD}/{type_invite}/101/{suffixe}", methode="GET"))
    assert client.lire_donnees.call_args_list == appels
    return resultat


MAC_OBSERVATION = "02:00:5E:00:53:0A"


def adresse_observee(ip, prefixe, famille):
    return {"ip-address": ip, "prefix": prefixe, "ip-address-type": famille}


def test_observation_qemu_double_pile_et_correlation(transport):
    _, client = transport
    config = {"net0": f"virtio={MAC_OBSERVATION}", "net1": "e1000",
              "ipconfig0": "ip=192.0.2.10/24"}
    observation = [
        {"name": "ens3", "hardware-address": MAC_OBSERVATION.lower(), "ip-addresses": [
            adresse_observee("192.0.2.20", 24, "ipv4"), adresse_observee("FE80:0::2", 64, "ipv6"),
        ]},
        {"name": "lo", "ip-addresses": [adresse_observee("127.0.0.1", 8, "ipv4")]},
        {"name": "virbr0", "ip-addresses": [], "commentaire": "marqueur-fictif-non-projete"},
    ]
    resultat = collecte_observation(client, config, {"result": observation})
    assert resultat == collecte_observation(client, dict(reversed(list(config.items()))), {
        "result": list(reversed(observation)),
    })
    assert resultat["statut"] == "complete"
    assert resultat["diagnostics"] == []
    assert resultat["correspondances"]["lignes"] == [
        {"cle": "net0", "etat": "etablie", "interfaces_observees": ["ens3"]},
        {"cle": "net1", "etat": "non_resolue", "interfaces_observees": []},
    ]
    observees = lignes(resultat, "observation")
    assert set(observees) == {"ens3", "lo", "virbr0"}
    adresses = {ligne["adresse"]: ligne for ligne in observees["ens3"]["adresses"]["valeur"]}
    assert adresses["fe80::2"]["portee"]["valeur"] == "link"
    assert adresses["192.0.2.20"]["portee"]["etat"] == "inconnu"
    assert observees["lo"]["adresses"]["valeur"][0]["portee"]["valeur"] == "host"
    assert "marqueur-fictif-non-projete" not in repr(resultat)
    assert interfaces_invite(resultat)["net0"]["adresses"]["valeur"][0]["adresse"] == "192.0.2.10"


@pytest.mark.parametrize("moderne", [True, False])
def test_observation_lxc_formats(transport, moderne):
    _, client = transport
    adresses = {"ip-addresses": [
        adresse_observee("192.0.2.5", 24, "inet"), adresse_observee("2001:db8::5", 64, "inet6"),
    ]} if moderne else {"inet": "192.0.2.5/24", "inet6": "2001:db8::5/64"}
    champ_mac = "hardware-address" if moderne else "hwaddr"
    resultat = collecte_observation(client, {"net0": f"name=eth0,hwaddr={MAC_OBSERVATION}"},
                                   [{"name": "eth1", champ_mac: MAC_OBSERVATION, **adresses}], "lxc")
    assert resultat["statut"] == "complete"
    assert resultat["sections"]["observation"]["source"] == "proxmox_interfaces_lxc"
    assert {a["adresse"] for a in lignes(resultat, "observation")["eth1"]["adresses"]["valeur"]} == {
        "192.0.2.5", "2001:db8::5",
    }
    assert resultat["correspondances"]["lignes"][0]["interfaces_observees"] == ["eth1"]


@pytest.mark.parametrize("doublon", ["declare", "observe", "declare_rejete", "observe_rejete"])
def test_observation_doublons_mac(transport, doublon):
    _, client = transport
    config = {"net0": f"virtio={MAC_OBSERVATION}"}
    observation = [{"name": "ens3", "hardware-address": MAC_OBSERVATION.lower()}]
    if doublon.startswith("declare"):
        config["net1"] = f"virtio={MAC_OBSERVATION}" + (",tag=invalide" if doublon.endswith("rejete") else "")
    else:
        observation.append({
            "name": "nom/invalide-fictif" if doublon.endswith("rejete") else "ens4",
            "hardware-address": MAC_OBSERVATION,
        })
    resultat = collecte_observation(client, config, {"result": observation})
    assert resultat["correspondances"]["lignes"][0] == {
        "cle": "net0", "etat": "ambigue",
        "interfaces_observees": ["ens3", "ens4"] if doublon == "observe" else ["ens3"],
    }
    assert all(c["etat"] == "ambigue" for c in resultat["correspondances"]["lignes"])
    assert "correspondance_ambigue" in {d["code"] for d in resultat["diagnostics"]}
    if doublon.endswith("rejete"):
        assert resultat["statut"] == "partielle"
    assert "nom/invalide-fictif" not in repr(resultat)


@pytest.mark.parametrize(("etat", "attendu", "statut"), [
    ("stopped", "non_applicable", "complete"), (None, "inconnu", "partielle"),
    ("unknown", "inconnu", "partielle"),
])
def test_observation_ne_sonde_pas_un_invite_non_confirme_actif(transport, etat, attendu, statut):
    _, client = transport
    resultat = collecte_observation(client, {"net0": "virtio"}, None, etat=etat)
    assert resultat["sections"]["observation"]["etat"] == attendu
    assert resultat["statut"] == statut
    assert resultat["correspondances"]["etat"] == "absence_observation"


@pytest.mark.parametrize("code", [
    "tls", "permissions", "authentification", "http", "delai_depasse", "json_invalide", "connexion",
    "redirection",
])
def test_observation_erreur_transport_preserve_configuration(transport, code):
    _, client = transport
    erreur = ErreurProxmox(code)
    erreur.args = ("message-fictif-a-masquer",)
    resultat = collecte_observation(client, {"net0": "virtio"}, erreur)
    assert resultat["statut"] == "partielle"
    assert resultat["diagnostics"] == [{"section": "observation", "source": "qemu_guest_agent", "code": code}]
    assert list(interfaces_invite(resultat)) == ["net0"]
    assert resultat["correspondances"]["lignes"] is None
    assert "message-fictif-a-masquer" not in repr(resultat)


@pytest.mark.parametrize(("reponse", "code"), [
    ({"result": {"error": {"class": "GenericError", "desc": "message-fictif"}}}, "agent_indisponible"),
    ({"result": {"error": {"class": "Unsupported", "desc": "message-fictif"}}}, "route_non_supportee"),
    ({"result": {"error": {"class": "CommandDisabled"}}}, "route_non_supportee"),
    ({"result": None}, "structure_invalide"),
    ([], "structure_invalide"),
])
def test_observation_reponse_inexploitable(transport, reponse, code):
    _, client = transport
    resultat = collecte_observation(client, {"net0": "virtio"}, reponse)
    assert resultat["statut"] == "partielle"
    assert resultat["diagnostics"][0]["code"] == code
    assert "message-fictif" not in repr(resultat)


def test_observation_partielle_avec_une_adresse_valide_et_sans_config(transport):
    _, client = transport
    resultat = collecte_observation(client, ErreurProxmox("permissions"), {"result": [
        {"name": "ens3", "ip-addresses": [
            adresse_observee("192.0.2.5", 24, "ipv4"),
            adresse_observee("valeur-brute-fictive", 64, "ipv6"),
            adresse_observee("2001:db8::5", True, "ipv6"),
        ]},
        {"name": "nom/invalide-fictif"},
    ]})
    assert resultat["statut"] == "partielle"
    assert resultat["sections"]["observation"]["nombre_rejets"] == 3
    assert lignes(resultat, "observation")["ens3"]["adresses"]["valeur"][0]["adresse"] == "192.0.2.5"
    assert resultat["correspondances"]["etat"] == "non_renseignee"
    assert "valeur-brute-fictive" not in repr(resultat)


def test_observation_preserve_diagnostic_cloud_init(transport):
    _, client = transport
    resultat = collecte_observation(client, {
        "net0": f"virtio={MAC_OBSERVATION}", "ipconfig0": "ip=192.0.2.10/24",
        "cicustom": reference_cicustom("network"),
    }, {"result": [{"name": "ens3", "hardware-address": MAC_OBSERVATION}]})
    assert resultat["statut"] == "partielle"
    assert resultat["diagnostics"][0]["code"] == "cloud_init_reseau_personnalise"
    assert resultat["correspondances"]["lignes"][0]["etat"] == "etablie"


def test_observation_lxc_nom_et_ip_communs_sans_mac_ne_suffisent_pas(transport):
    _, client = transport
    resultat = collecte_observation(client, {"net0": "name=eth0,ip=192.0.2.5/24"}, [
        {"name": "eth0", "inet": "192.0.2.5/24"},
    ], "lxc")
    assert resultat["correspondances"]["lignes"] == [
        {"cle": "net0", "etat": "non_resolue", "interfaces_observees": []},
    ]


def test_observation_integralement_rejetee_preserve_configuration(transport):
    _, client = transport
    resultat = collecte_observation(client, {"net0": f"virtio={MAC_OBSERVATION}"}, {"result": [
        {"name": "ens3", "hardware-address": MAC_OBSERVATION},
        {"name": "ens3", "hardware-address": "02:00:5e:00:53:0b"},
    ]})
    assert resultat["statut"] == "partielle"
    assert resultat["sections"]["observation"]["etat"] == "indisponible"
    assert resultat["sections"]["observation"]["nombre_rejets"] == 2
    assert resultat["correspondances"]["lignes"] is None


@pytest.mark.parametrize(("mac", "etat"), [
    ("00:00:00:00:00:00", "non_resolue"),
    ("FF:FF:FF:FF:FF:FF", "non_resolue"),
    ("01:00:5e:00:00:01", "non_resolue"),
    ("02:00:5e:00:53:0a", "etablie"),
])
def test_observation_mac_conservee_et_eligibilite_a_la_correlation(transport, mac, etat):
    _, client = transport
    resultat = collecte_observation(client, {"net0": f"virtio={mac}"}, {"result": [
        {"name": "ens3", "hardware-address": mac},
    ]})
    assert resultat["statut"] == "complete"
    assert resultat["diagnostics"] == []
    assert interfaces_invite(resultat)["net0"]["mac"]["valeur"] == mac.lower()
    assert lignes(resultat, "observation")["ens3"]["mac"]["valeur"] == mac.lower()
    assert resultat["correspondances"]["lignes"] == [{
        "cle": "net0", "etat": etat, "interfaces_observees": ["ens3"] if etat == "etablie" else [],
    }]


@pytest.mark.parametrize("conserver_autre_interface", [True, False])
def test_observation_ambiguite_sans_candidat_projete(transport, conserver_autre_interface):
    _, client = transport
    observation = [
        {"name": "nom/invalide-fictif-1", "hardware-address": MAC_OBSERVATION},
        {"name": "nom/invalide-fictif-2", "hardware-address": MAC_OBSERVATION.lower()},
    ]
    if conserver_autre_interface:
        observation.append({"name": "lo"})
    resultat = collecte_observation(client, {"net0": f"virtio={MAC_OBSERVATION}"}, {"result": observation})
    assert resultat["statut"] == "partielle"
    assert resultat["diagnostics"] == [
        {"section": "observation", "source": "qemu_guest_agent", "code": "correspondance_ambigue"},
        {"section": "observation", "source": "qemu_guest_agent", "code": "lignes_rejetees", "nombre": 2},
    ]
    if conserver_autre_interface:
        assert set(lignes(resultat, "observation")) == {"lo"}
        assert resultat["correspondances"]["lignes"] == [
            {"cle": "net0", "etat": "non_resolue", "interfaces_observees": []},
        ]
    else:
        assert resultat["correspondances"]["etat"] == "absence_observation"
        assert resultat["correspondances"]["lignes"] is None
    assert "nom/invalide-fictif" not in repr(resultat)


@pytest.mark.parametrize("type_invite", ["qemu", "lxc"])
def test_lecture_configuration_par_cible_resolue_sans_nouvel_inventaire(transport, type_invite):
    _, client = transport
    client.lire_donnees.return_value = {}
    cible = reseau_proxmox._resoudre_invite(101, [invite(type_invite, etat="stopped")])
    section, rejets_mac, liens = reseau_proxmox._lire_configuration_invite(client, cible)
    client.lire_donnees.assert_called_once_with(chemin_invite(type_invite), methode="GET")
    assert cible.etat == "stopped"
    assert section == {"etat": "connu", "lignes": [], "nombre_rejets": 0, "diagnostics": []}
    assert rejets_mac == liens == {}


@pytest.mark.parametrize(("vmid", "type_invite", "noeud"), [
    (True, "qemu", NOEUD), ("101", "qemu", NOEUD), (101, "node", NOEUD),
    (101, "lxc", "pve/exemple"),
])
def test_cible_invalide_refusee_avant_construction_de_route(vmid, type_invite, noeud):
    with pytest.raises((ValueError, RuntimeError)):
        reseau_proxmox._CibleInvite(vmid, type_invite, noeud, "running")


def test_resolution_sur_inventaire_fourni_rejette_une_identite_ambigue():
    with pytest.raises(RuntimeError, match="ambigu"):
        reseau_proxmox._resoudre_invite(101, [invite(), invite(vmid="101", etat="stopped")])


def test_lecture_configuration_erreur_assainie_sans_relance(transport):
    _, client = transport
    erreur = ErreurProxmox("permissions")
    erreur.args = (MARQUEUR,)
    client.lire_donnees.side_effect = erreur
    cible = reseau_proxmox._resoudre_invite(101, [invite()])
    collecte = reseau_proxmox._lire_configuration_invite(client, cible)
    assert collecte == ({"etat": "indisponible", "diagnostics": ["permissions"]}, {}, {})
    assert reseau_proxmox._occurrences_mac_invite(cible, *collecte) == ([], {
        "occurrences_rejetees": 0, "liens_invalides": 0, "diagnostics": [],
    })
    client.lire_donnees.assert_called_once_with(chemin_invite("qemu"), methode="GET")


@pytest.mark.parametrize(("type_invite", "net"), [
    ("qemu", f"virtio={MAC_OBSERVATION},bridge=vmbr-exemple,tag=42,trunks=50-51"),
    ("lxc", f"name=eth0,hwaddr={MAC_OBSERVATION},bridge=vmbr-exemple,tag=42,trunks=50;51"),
])
@pytest.mark.parametrize(("lien", "attendu"), [
    ("1", True), ("0", False), ("YES", True), ("off", False), ("true", True), ("No", False),
    (None, None), (MARQUEUR, {"etat": "indisponible"}),
])
def test_occurrence_link_down_declare_sans_extension_du_resultat_public(type_invite, net, lien, attendu):
    cible = reseau_proxmox._resoudre_invite(101, [invite(type_invite, etat="stopped")])
    valeur = net if lien is None else f"{net},link_down={lien}"
    collecte = reseau_proxmox._extraire_configuration_invite({"net0": valeur}, type_invite)
    section = collecte[0]
    assert section["nombre_rejets"] == 0
    assert "link_down" not in section["lignes"][0]
    occurrences, bilan = reseau_proxmox._occurrences_mac_invite(cible, *collecte)
    assert occurrences == [{
        "vmid": 101, "type": type_invite, "noeud": NOEUD, "etat": "arrete",
        "interface": "net0", "mac": MAC_OBSERVATION.lower(), "qualite": "validee",
        "bridge": {"etat": "connu", "valeur": "vmbr-exemple"},
        "vlan": {"etat": "connu", "valeur": 42},
        "trunks": {"etat": "connu", "valeur": [50, 51]},
        "link_down": attendu,
    }]
    invalide = lien == MARQUEUR
    assert bilan == {
        "occurrences_rejetees": 0, "liens_invalides": int(invalide),
        "diagnostics": [
            {"source": "configuration_courante", "code": "structure_invalide", "vmid": 101, "nombre": 1},
        ] if invalide else [],
    }


def test_occurrences_mac_rejetees_sans_raccordement_et_compatibles_avec_audit():
    from labpilot.reseau.audit_mac_contrats import construire_audit_mac

    cible = reseau_proxmox._resoudre_invite(101, [invite(etat={"etat_brut": MARQUEUR})])
    mac = MAC_OBSERVATION.lower()
    autre = "02:00:5e:00:53:0b"
    configuration = {
        "net0": f"virtio={MAC_OBSERVATION},bridge=vmbr-exemple",
        "net1": f"virtio={MAC_OBSERVATION},macaddr={mac},e1000={autre},bridge={MARQUEUR},link_down=1",
        "net2": "virtio=00:00:00:00:00:00",
        "net3": "virtio=ff:ff:ff:ff:ff:ff",
        "net4": "virtio=01:00:5e:00:00:01,tag=invalide",
        "net01": f"virtio={mac}",
        "net99999": f"virtio={mac}",
        "commentaire": MARQUEUR,
    }
    collecte = reseau_proxmox._extraire_configuration_invite(configuration, cible.type_invite)
    occurrences, bilan = reseau_proxmox._occurrences_mac_invite(cible, *collecte)
    assert [(o["interface"], o["mac"], o["qualite"]) for o in occurrences] == [
        ("net0", mac, "validee"), ("net1", mac, "indice_ligne_rejetee"),
        ("net1", autre, "indice_ligne_rejetee"),
    ]
    assert all(o["etat"] is None for o in occurrences)
    assert all(not {"bridge", "vlan", "trunks", "link_down"} & o.keys() for o in occurrences[1:])
    assert {ligne["mac"]["valeur"] for ligne in collecte[0]["lignes"]} >= {
        "00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff",
    }
    assert MARQUEUR not in repr(occurrences)
    inverse = dict(reversed(list(configuration.items())))
    assert (occurrences, bilan) == reseau_proxmox._occurrences_mac_invite(
        cible, *reseau_proxmox._extraire_configuration_invite(inverse, cible.type_invite),
    )
    assert bilan["occurrences_rejetees"] == 2
    assert bilan["liens_invalides"] == 0
    audit = construire_audit_mac({
        "recenses": 1, "cibles_non_resolues": 0, "completes": 0, "partielles": 1,
        "indisponibles": 0, "non_tentees": 0, "interrompues": 0,
    }, occurrences, diagnostics=bilan["diagnostics"])
    assert audit["groupes"][0]["constat"] == "indice_a_confirmer"
    assert audit["groupes"][0]["evaluations"][0]["scenario"] == "etat_inconnu"


def test_projection_audit_signale_cle_lxc_non_canonique_sans_modifier_inventaire(transport):
    _, client = transport
    config = {"net01": f"name=eth0,hwaddr={MAC_OBSERVATION}"}
    resultat = collecte_invite(client, config, "lxc")
    assert resultat["statut"] == "complete"
    assert set(interfaces_invite(resultat)) == {"net01"}
    assert resultat["diagnostics"] == []

    cible = reseau_proxmox._resoudre_invite(101, [invite("lxc")])
    collecte = reseau_proxmox._extraire_configuration_invite(config, "lxc")
    occurrences, bilan = reseau_proxmox._occurrences_mac_invite(cible, *collecte)
    assert occurrences == []
    assert bilan == {
        "occurrences_rejetees": 1, "liens_invalides": 0,
        "diagnostics": [
            {"source": "configuration_courante", "code": "structure_invalide", "vmid": 101, "nombre": 1},
        ],
    }
    assert "net01" not in repr(bilan)


@pytest.mark.parametrize("mac", ["00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff", "01:00:5e:00:00:01"])
def test_projection_audit_ne_compte_pas_les_mac_speciales_sur_cles_invalides(mac):
    cible = reseau_proxmox._resoudre_invite(101, [invite("lxc")])
    collecte = reseau_proxmox._extraire_configuration_invite({
        "net01": f"name=eth0,hwaddr={mac}",
        "net99999": f"name=eth1,hwaddr={mac}",
    }, "lxc")
    assert collecte[0]["nombre_rejets"] == 1
    assert reseau_proxmox._occurrences_mac_invite(cible, *collecte) == ([], {
        "occurrences_rejetees": 0, "liens_invalides": 0, "diagnostics": [],
    })


def test_projection_audit_signale_un_lien_invalide_meme_sans_mac_eligible():
    cible = reseau_proxmox._resoudre_invite(101, [invite("qemu")])
    collecte = reseau_proxmox._extraire_configuration_invite({
        "net0": f"virtio,link_down={MARQUEUR}",
    }, "qemu")
    assert collecte[0]["nombre_rejets"] == 0
    occurrences, bilan = reseau_proxmox._occurrences_mac_invite(cible, *collecte)
    assert occurrences == []
    assert bilan["occurrences_rejetees"] == 0
    assert bilan["liens_invalides"] == 1
    assert MARQUEUR not in repr(bilan)
