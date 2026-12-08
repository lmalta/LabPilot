import hashlib
import json
from types import SimpleNamespace

import pytest

from labpilot import stockage_blocs, stockage_local, stockage_lvm, stockage_montages
from labpilot.stockage_contrats import ProfilRessource, RegleDiagnostic, RegleSection


pytestmark = pytest.mark.usefixtures("interdire_commandes_stockage")


def test_findmnt_indisponible_conserve_les_blocs(simuler_montages_stockage, donnees_stockage):
    resultat = simuler_montages_stockage(None, diagnostic="outil_absent")
    assert resultat["statut"] == "partielle" and set(donnees_stockage.ressources(resultat)) == {"8:0"}
    assert resultat["sections"]["montages"]["etat"] == "indisponible"
    assert resultat["sections"]["systemes_fichiers"]["etat"] == "indisponible"


# Empreintes du JSON public avant découpage, ordre des champs inclus.
@pytest.mark.parametrize("etat,empreinte_blocs,empreinte_stockage", [
    ("complete", "bff144f78c184342621d7dc8f72f0c0ff6e5cfdfc51952d822bb54059ca0da31",
     "4ca8f474bff8731dfd156dd898a833b01669a1a3d23a013636d3c96df078a70b"),
    ("partielle", "f8d2783d815b98d4b17e089f557f9936cd3d2f22982a06193487f0843bbb3590",
     "8936af22767288d4f0db2b0804c30c4e50ef7e5fba3b68b4d0d63da75c3db80e"),
    ("indisponible", "405c3f342d23bea433e8975b1ad9f27035815dbe1b53c34acb96f823774ea2bd",
     "bbc100eef08f3d34b278356c9c3721d196506a16b69744480f7a42b74f766a59"),
])
def test_sorties_publiques_identiques_a_la_reference(
    monkeypatch, simuler_rapports_zfs, etat, empreinte_blocs, empreinte_stockage,
):
    def uuid(numero):
        return f"A{numero:05d}-bcDE-Fghi-JKLm-nOpQ-rSTu-V01234"

    disque = {"name": "sda", "kname": "sda", "type": "disk", "size": "9007199254740993", "rm": False,
              "ro": False, "maj:min": "8:0"}
    montage = {"id": 42, "parent": 42, "source": "/dev/sda", "target": "/", "fstype": "ext4",
               "fsroot": "/", "maj:min": "8:0"}
    blocs = ([disque], None)
    montages = ([montage], None)
    rapports = {
        "pv": ([dict(pv_uuid=uuid(1), pv_name="/dev/sda", pv_size="1000", pv_free="500", pv_major="8",
                     pv_minor="0", vg_uuid=uuid(10), vg_name="groupe")], None),
        "vg": ([dict(vg_uuid=uuid(10), vg_name="groupe", vg_size="1000", vg_free="500")], None),
        "lv": ([dict(lv_uuid=uuid(20), lv_name="volume", vg_uuid=uuid(10), vg_name="groupe",
                     lv_size="500", lv_attr="-wi-a-----", segtype="linear")], None),
    }
    compteurs = dict(f_blocks=100, f_frsize=4096, f_bfree=70, f_bavail=60, f_files=1000, f_ffree=800, f_favail=700)
    if etat == "partielle":
        blocs = ([disque, {}], None)
        montages = ([montage], "avertissement_findmnt")
        rapports["vg"] = (None, "permissions_insuffisantes")
    elif etat == "indisponible":
        blocs, montages = (None, "outil_absent"), (None, "delai_depasse")
        rapports = dict.fromkeys(rapports, (None, "outil_absent"))
    appels = []

    def simuler(nom, valeur):
        def repondre(*_):
            appels.append(nom)
            return valeur

        return repondre

    monkeypatch.setattr(stockage_blocs, "_collecter_lsblk", simuler("lsblk", blocs))
    monkeypatch.setattr(stockage_montages, "_collecter_findmnt", simuler("findmnt", montages))
    monkeypatch.setattr(stockage_montages, "_mesurer_montage", simuler("fstatvfs", (compteurs, None)))
    monkeypatch.setattr(stockage_lvm, "_rapports_lvm", simuler("lvm", rapports))
    appels_zfs, _ = simuler_rapports_zfs() if etat != "indisponible" else simuler_rapports_zfs(("absent",) * 3)
    resultat_blocs = stockage_local.etat_blocs_locaux()
    assert appels_zfs == []
    resultat_stockage = stockage_local.etat_stockage_local()
    assert len(appels_zfs) == 3
    assert resultat_stockage["statut"] == etat
    sections_zfs = {"zfs_pools", "zfs_datasets", "zfs_vdevs"}
    assert sections_zfs <= resultat_stockage["sections"].keys()
    projection_linux = {
        **resultat_stockage,
        "sections": {nom: section for nom, section in resultat_stockage["sections"].items() if nom not in sections_zfs},
        "diagnostics": [d for d in resultat_stockage["diagnostics"] if d["section"] not in sections_zfs],
    }
    for resultat, empreinte in ((resultat_blocs, empreinte_blocs), (projection_linux, empreinte_stockage)):
        assert resultat["statut"] == etat
        sortie = json.dumps(resultat, ensure_ascii=False, allow_nan=False).encode()
        assert hashlib.sha256(sortie).hexdigest() == empreinte
    mesures = ["fstatvfs"] if etat == "complete" else []
    assert appels == ["lsblk", "lsblk", "findmnt", *mesures, "lvm"]


@pytest.mark.parametrize("attribut,definition", [
    ("_SECTIONS", {"blocs": RegleSection({"autre"}, {"lsblk"})}),
    ("_RESSOURCES", {"bloc": ProfilRessource(stockage_blocs._BLOC.identifiant, {})}),
    ("_DIAGNOSTICS", {"outil_absent": RegleDiagnostic("information", False)}),
    ("_DIAGNOSTICS", {"couverture_limitee": RegleDiagnostic("information", False)}),
    ("_DEMANDE", {"blocs": frozenset()}),
])
def test_composition_refuse_les_collisions(attribut, definition):
    contribution = dict(_SECTIONS={}, _RESSOURCES={}, _DIAGNOSTICS={}, _DEMANDE={}, _METHODES=set(), _PORTEES=set())
    contribution[attribut] = definition
    with pytest.raises(ValueError, match="Définitions contradictoires"):
        stockage_local._composer_profil(stockage_blocs, SimpleNamespace(**contribution))
