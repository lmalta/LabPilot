"""Configurations synthétiques uniquement, aucune ouverture du transport."""

import json
from unittest.mock import Mock, call

import pytest

from labpilot.proxmox.proxmox_http import ErreurProxmox
from labpilot.stockage.proxmox import collecte, inventaire_stockage_invite_proxmox
from labpilot.stockage.stockage_contrats import CAPACITE_MAX


_VM = {"type": "qemu", "node": "pve-1", "vmid": 123, "status": "stopped"}
_CT = {"type": "lxc", "node": "pve2", "vmid": 456, "status": "running"}
_INDEX = call("/api2/json/cluster/resources?type=vm", methode="GET")
_DISQUE = "local-lvm:vm-123-disk-0,size=32G"
_CAPACITE = "capacite_provisionnee_octets"


@pytest.fixture(autouse=True)
def api(monkeypatch, interdire_commandes_stockage):
    def interdit(*args, **kwargs):
        pytest.fail("Transport réel interdit.")

    monkeypatch.setattr(collecte, "TransportProxmox", interdit)
    client = Mock(spec_set=["lire_donnees"])
    monkeypatch.setattr(collecte, "_transport", lambda: client)
    return client.lire_donnees


def lire(api, configuration, invite=_VM):
    api.side_effect = [[_CT, _VM], configuration]
    return inventaire_stockage_invite_proxmox(invite["vmid"])


def volumes(resultat):
    section = resultat["sections"]["volumes"]
    return {r["identite"]["identifiant_natif"]: r for r in section["ressources"]}


def codes(resultat):
    return {d["code"] for d in resultat["diagnostics"]}


def test_qemu_courant_sans_observation_ni_total(api):
    configuration = {
        "scsihw": "virtio-scsi-single", "scsi0": _DISQUE,
        "virtio1": "file=local:123/vm-123-disk-1.qcow2,size=2GiB,cache=none",
        "sata0": "/dev/disk/by-id/prive-fictif,size=10T",
        "ide0": "local:iso/prive-fictif.iso,media=cdrom,size=1G",
        "ide1": "none,media=cdrom", "ide2": "local:123/vm-123-cloudinit.qcow2,media=cdrom,size=4M",
        "efidisk0": "volume=local-lvm:vm-123-disk-2,efitype=4m,size=4M",
        "tpmstate0": "local-lvm:vm-123-disk-3,version=v2.0,size=4M",
        "unused0": _DISQUE, "scsi1": "file=/srv/prive-fictif.raw,size=1024",
        "cipassword": "prive-fictif", "args": "prive-fictif", "description": "prive-fictif",
    }
    resultat = lire(api, configuration)
    assert api.call_args_list == [_INDEX, call("/api2/json/nodes/pve-1/qemu/123/config?current=1", methode="GET")]
    assert resultat["statut"] == "complete" and not codes(resultat)
    assert resultat["perimetre"]["equipement"] == "qemu/pve-1/123"
    assert set(resultat["sections"]) == {"volumes"}
    sortie = json.dumps(resultat)
    assert all(mot not in sortie for mot in ("prive-fictif", "/dev/", "/srv/", "vm-123", "cipassword"))
    items = volumes(resultat)
    assert {cle: v["etat_natif"]["valeur"] for cle, v in items.items()} == {
        "scsi0": "disque", "virtio1": "disque", "sata0": "disque", "ide0": "iso",
        "ide1": "lecteur_optique", "ide2": "cloud_init", "efidisk0": "efi", "tpmstate0": "tpm",
        "unused0": "inutilise", "scsi1": "disque",
    }
    assert items["scsi1"]["identite"]["type_ressource"] == "fichier_hote"
    assert items["sata0"]["identite"]["type_ressource"] == "peripherique_declare"
    assert items["ide1"]["identite"]["type_ressource"] == "lecteur_vide"
    for cle, volume in items.items():
        assert set(volume["capacites"]) == {_CAPACITE}
        assert all(v["etat"] == "non_demande" for v in volume["occupation"].values())
        info = volume["capacites"][_CAPACITE]
        if cle in ("ide0", "ide1", "sata0"):
            assert info == {"etat": "non_applicable", "valeur": None}
        else:
            assert info["provenance"]["perimetre_mesure"] == {
                "ressource": volume["identite"], "portee": "configuration_courante", "nature": "logique",
            }
    for cle in ("scsi0", "unused0"):
        assert items[cle]["capacites"][_CAPACITE]["valeur"] == str(32 * 1024**3)
        lien, = items[cle]["relations"]["valeur"]
        assert lien["etat"] == "non_resolue" and lien["cible"] == {"reference_native": "local-lvm"}
    assert items["ide2"]["capacites"][_CAPACITE]["valeur"] == str(4 * 1024**2)


def test_lxc_racine_bind_peripherique_et_inutilise(api):
    resultat = lire(api, {
        "rootfs": "volume=zfs:subvol-456-disk-0,size=8G",
        "mp0": "/srv/prive-fictif,mp=/mnt/prive-fictif,ro=1",
        "mp1": "/dev/prive-fictif,mp=/data", "mp2": "local:456/vm-456-disk-1.raw,mp=/cache,size=1T",
        "unused255": "local-lvm:vm-456-disk-2",
    }, _CT)
    assert api.call_args_list == [_INDEX, call("/api2/json/nodes/pve2/lxc/456/config?current=1", methode="GET")]
    assert resultat["perimetre"]["equipement"] == "lxc/pve2/456"
    assert resultat["statut"] == "partielle" and codes(resultat) == {"taille_absente", "couverture_limitee"}
    assert "prive-fictif" not in json.dumps(resultat)
    items = volumes(resultat)
    assert items["rootfs"]["etat_natif"]["valeur"] == "racine"
    assert items["rootfs"]["capacites"][_CAPACITE]["valeur"] == str(8 * 1024**3)
    assert items["mp0"]["identite"]["type_ressource"] == "montage_bind"
    assert items["mp1"]["identite"]["type_ressource"] == "peripherique_declare"
    for cle in ("mp0", "mp1"):
        assert items[cle]["relations"]["etat"] == "non_applicable"
        assert items[cle]["capacites"][_CAPACITE]["etat"] == "non_applicable"
    assert items["mp2"]["etat_natif"]["valeur"] == "montage"
    assert items["mp2"]["relations"]["valeur"][0]["cible"] == {"reference_native": "local"}
    assert items["unused255"]["capacites"][_CAPACITE] == {"etat": "inconnu", "valeur": None}


@pytest.mark.parametrize("texte,octets", [
    ("0", 0), ("1K", 1024), ("1KiB", 1024), ("2M", 2**21), ("2MiB", 2**21),
    ("1.5G", 3 * 2**29), ("1GiB", 2**30), ("1T", 2**40), ("1.25TiB", 5 * 2**38),
    ("9007199254740993", 2**53 + 1), ("0.0009765625K", 1), (str(CAPACITE_MAX), CAPACITE_MAX),
])
def test_octets_exacts(api, texte, octets):
    resultat = lire(api, {"scsi0": f"pool:vm-123-disk-0,size={texte}"})
    assert volumes(resultat)["scsi0"]["capacites"][_CAPACITE]["valeur"] == str(octets)
    assert resultat["statut"] == "complete"


@pytest.mark.parametrize("texte", ["", "-1", "1.1", "1.1K", "1KB", "G", "1e9", "2P", "nan", "9"*129,
                                    str(CAPACITE_MAX + 1), "1G,size=2G"])
def test_taille_invalide_conserve_source_et_autre_disque(api, texte):
    resultat = lire(api, {"scsi0": f"pool:vm-123-disk-0,size={texte}", "scsi1": _DISQUE})
    items = volumes(resultat)
    assert "taille_invalide" in codes(resultat) and resultat["statut"] == "partielle"
    assert items["scsi0"]["capacites"][_CAPACITE]["etat"] == "inconnu"
    assert items["scsi0"]["relations"]["valeur"][0]["cible"] == {"reference_native": "pool"}
    assert items["scsi1"]["capacites"][_CAPACITE]["etat"] == "connu"


@pytest.mark.parametrize("vmid", [True, False, None, "123", 123.0, -1, 0, 99, 10**9, "../123"])
def test_vmid_avant_transport(monkeypatch, vmid):
    monkeypatch.setattr(collecte, "_transport", lambda: pytest.fail("Transport prématuré"))
    with pytest.raises(ValueError, match="VMID"):
        inventaire_stockage_invite_proxmox(vmid)


@pytest.mark.parametrize("liste", [
    None, {}, [], [_CT], [None], [_VM, _VM], [_VM, {**_CT, "vmid": 123}],
    [_VM, {**_VM, "vmid": "123"}], [{**_VM, "vmid": 123.0}], [{**_VM, "node": "../prive-fictif"}],
    [{**_VM, "node": "a.b"}], [{**_VM, "type": "autre"}], [_VM] * 10001,
])
def test_aucune_configuration_sans_cible_unique(api, liste):
    api.return_value = liste
    resultat = inventaire_stockage_invite_proxmox(123)
    api.assert_called_once_with("/api2/json/cluster/resources?type=vm", methode="GET")
    assert resultat["statut"] == "indisponible"
    assert resultat["sections"]["volumes"]["ressources"] is None
    assert "prive-fictif" not in json.dumps(resultat)


@pytest.mark.parametrize("code", ["permissions", "authentification", "tls", "delai_depasse", "json_invalide"])
@pytest.mark.parametrize("configuration", [False, True])
def test_refus_sans_repli(api, code, configuration):
    api.side_effect = ([[_VM]] if configuration else []) + [ErreurProxmox(code)]
    resultat = inventaire_stockage_invite_proxmox(123)
    assert api.call_count == 1 + configuration
    assert codes(resultat) == {code, "couverture_non_etablie"}
    assert resultat["statut"] == "indisponible"


@pytest.mark.parametrize("configuration", [None, [], "prive-fictif", {1: "prive-fictif"},
                                            {"scsi0": None}, {"scsi0": "a"*8193}, dict.fromkeys(range(1025))])
def test_configuration_inexploitable(api, configuration):
    resultat = lire(api, configuration)
    assert resultat["statut"] == "indisponible" and "prive-fictif" not in json.dumps(resultat)


@pytest.mark.parametrize("cle,texte", [
    ("scsi01", _DISQUE), ("scsi31", _DISQUE), ("ide4", _DISQUE), ("virtio16", _DISQUE),
    ("scsi1", "file=pool:disque,volume=autre:disque"), ("scsi1", "/dev/../prive-fictif"),
    ("scsi1", "pool:../prive-fictif"), ("scsi1", "https://prive-fictif"),
    ("scsi1", "pool:prive-fictif\n"), ("scsi1", {}), ("scsi1", "size=1G"),
])
def test_rejet_localise_et_assaini(api, cle, texte):
    resultat = lire(api, {cle: texte, "scsi0": _DISQUE})
    assert resultat["statut"] == "partielle" and set(volumes(resultat)) == {"scsi0"}
    assert resultat["sections"]["volumes"]["nombre_rejets"] == 1
    assert codes(resultat) == {"lignes_rejetees", "couverture_limitee"}
    assert "prive-fictif" not in json.dumps(resultat)


def test_vm_sans_disque_et_conteneur_sans_racine(api):
    vide = lire(api, {"memory": 1024})
    assert vide["statut"] == "complete" and volumes(vide) == {}
    incomplet = lire(api, {"mp0": "pool:subvol-456-disk-1,mp=relatif,size=2G"}, _CT)
    assert {"racine_absente", "destination_invalide"} <= codes(incomplet)
    assert incomplet["statut"] == "partielle" and volumes(incomplet)["mp0"]["capacites"][_CAPACITE]["etat"] == "connu"
    assert lire(api, {}, _CT)["statut"] == "indisponible"


def test_media_contradictoire_et_configuration_non_publiee(api):
    resultat = lire(api, {
        "ide0": "pool:iso/prive-fictif.iso,media=disk,size=12G",
        "ide1": "pool:cloudinit,media=cdrom,size=4M",
        "ide2": "cdrom,media=cdrom",
        "sata0": "pool:vm-123-disk-0,serial=prive-fictif,size=10G",
    })
    items = volumes(resultat)
    assert codes(resultat) == {"media_incoherent", "couverture_limitee"}
    assert items["ide0"]["etat_natif"] == {"etat": "inconnu", "valeur": None}
    assert items["ide0"]["capacites"][_CAPACITE] == {"etat": "inconnu", "valeur": None}
    assert items["ide0"]["relations"]["valeur"][0]["cible"] == {"reference_native": "pool"}
    assert items["ide1"]["etat_natif"]["valeur"] == "cloud_init"
    assert items["ide2"]["identite"]["type_ressource"] == "peripherique_declare"
    assert items["sata0"]["capacites"][_CAPACITE]["valeur"] == str(10 * 1024**3)
    assert "prive-fictif" not in json.dumps(resultat)


@pytest.mark.parametrize("vmid", [100, 999_999_999])
def test_bornes_vmid_et_noeud_court(api, vmid):
    api.side_effect = [[{**_VM, "vmid": vmid, "node": "a"}], {"scsi30": _DISQUE}]
    resultat = inventaire_stockage_invite_proxmox(vmid)
    assert resultat["statut"] == "complete"
    assert resultat["perimetre"]["equipement"] == f"qemu/a/{vmid}"


def test_proprietes_etrangeres_aux_disques(api):
    resultat = lire(api, {"scsihw": "virtio-scsi-pci", "virtiofs0": "dirid=prive-fictif",
                          "virtiofs1": "dirid=autre", "scsi0": _DISQUE})
    assert resultat["statut"] == "complete" and not codes(resultat)
    assert resultat["sections"]["volumes"]["nombre_rejets"] == 0
    assert set(volumes(resultat)) == {"scsi0"}
    resultat = lire(api, {"rootfs": _DISQUE, "dev0": "/dev/prive-fictif", "net0": "name=eth0"}, _CT)
    assert resultat["statut"] == "complete" and set(volumes(resultat)) == {"rootfs"}


@pytest.mark.parametrize("bus,maximum", [
    ("ide", 3), ("scsi", 30), ("virtio", 15), ("sata", 5),
    ("efidisk", 0), ("tpmstate", 0), ("unused", 255),
])
def test_bornes_qemu(api, bus, maximum):
    dernier = f"{bus}{maximum}"
    resultat = lire(api, {dernier: _DISQUE, f"{bus}{maximum + 1}": _DISQUE})
    assert set(volumes(resultat)) == {dernier}
    assert resultat["sections"]["volumes"]["nombre_rejets"] == 1


@pytest.mark.parametrize("bus", ["mp", "unused"])
def test_bornes_lxc(api, bus):
    valeur = _DISQUE + (",mp=/data" if bus == "mp" else "")
    resultat = lire(api, {"rootfs": _DISQUE, f"{bus}255": valeur, f"{bus}256": valeur}, _CT)
    assert set(volumes(resultat)) == {"rootfs", f"{bus}255"}
    assert resultat["sections"]["volumes"]["nombre_rejets"] == 1


@pytest.mark.parametrize("cle,texte", [
    ("ide0", "pool:vm-123-disk-0,media="),
    ("scsi0", "pool:vm-123-disk-0,media=prive-fictif"),
    ("ide0", "pool:iso/test.iso,media=cdrom,media=cdrom"),
    ("ide0", "pool:vm-123-disk-0,media=disk,media=cdrom"),
    ("sata0", "pool:cloudinit,media=disk"),
    ("virtio0", "pool:iso/test.iso,media=cdrom"),
    ("ide0", "pool:iso/test.img,media=cdrom,format=raw"),
    ("ide0", "pool:123/vm-123-disk-0.qcow2,media=cdrom"),
    ("ide0", "pool:iso/test.iso,media=cdrom,snapshot=1"),
])
def test_media_incertain_conserve_le_stockage(api, cle, texte):
    resultat = lire(api, {cle: texte + ",size=8G", "scsi1": _DISQUE})
    assert resultat["statut"] == "partielle" and resultat["sections"]["volumes"]["nombre_rejets"] == 0
    assert "media_incoherent" in codes(resultat)
    assert ("option_dupliquee" in codes(resultat)) == (texte.count("media=") == 2)
    item = volumes(resultat)[cle]
    assert item["etat_natif"] == item["capacites"][_CAPACITE] == {"etat": "inconnu", "valeur": None}
    assert item["relations"]["valeur"][0]["cible"] == {"reference_native": "pool"}
    assert volumes(resultat)["scsi1"]["capacites"][_CAPACITE]["valeur"] == str(32 * 1024**3)
    assert "prive-fictif" not in json.dumps(resultat)


@pytest.mark.parametrize("reference", ["none", "cdrom"])
def test_source_optique_sans_media_et_contradiction(api, reference):
    resultat = lire(api, {"ide0": reference, "ide1": reference + ",media=disk"})
    items = volumes(resultat)
    assert items["ide0"]["etat_natif"]["valeur"] == "lecteur_optique"
    assert items["ide1"]["etat_natif"]["etat"] == "inconnu"
    assert items["ide1"]["capacites"][_CAPACITE]["etat"] == "non_applicable"
    assert codes(resultat) == {"media_incoherent", "couverture_limitee"}


def test_references_opaques_et_separateurs(api):
    resultat = lire(api, {
        "scsi0": "volume=pool:0.0.0.scsi-1:prive-fictif,, ,size=1.5GiB,",
        "ide0": "file=local:iso/prive-fictif.IMG,media=cdrom",
        "sata0": "/dev/mapper/prive-fictif",
    })
    items = volumes(resultat)
    assert resultat["statut"] == "complete" and "prive-fictif" not in json.dumps(resultat)
    assert items["scsi0"]["capacites"][_CAPACITE]["valeur"] == str(3 * 2**29)
    assert items["scsi0"]["relations"]["valeur"][0]["cible"] == {"reference_native": "pool"}
    assert items["ide0"]["etat_natif"]["valeur"] == "iso"
    assert items["sata0"]["identite"]["type_ressource"] == "peripherique_declare"


def test_alias_cdrom_et_collision(api):
    iso = "local:iso/test.iso,media=cdrom"
    assert set(volumes(lire(api, {"cdrom": iso}))) == {"ide2"}
    resultat = lire(api, {"cdrom": iso, "ide2": _DISQUE, "scsi0": _DISQUE})
    assert set(volumes(resultat)) == {"scsi0"}
    assert resultat["sections"]["volumes"]["nombre_rejets"] == 2


@pytest.mark.parametrize("invite", [_VM, _CT])
def test_unused_exige_un_identifiant_de_volume(api, invite):
    configuration = {"unused0": "/dev/prive-fictif", "unused1": _DISQUE}
    if invite == _CT:
        configuration["rootfs"] = _DISQUE
    resultat = lire(api, configuration, invite)
    assert "unused0" not in volumes(resultat) and "unused1" in volumes(resultat)
    assert resultat["sections"]["volumes"]["nombre_rejets"] == 1
