"""Intégration des trois rapports ZFS et de la vue Linux locale."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event

import pytest

from labpilot import (
    stockage_blocs, stockage_local, stockage_lvm, stockage_montages, stockage_processus,
    stockage_zfs, stockage_zfs_datasets, stockage_zfs_topologie,
)
from labpilot.stockage_contrats import construire_resultat_stockage
from labpilot.stockage_linux_commun import _identite_locale
from labpilot.stockage_zfs_assemblage import _CONFLIT, _ajouter_lien_pool, _inventaire_zfs
from test_stockage_zfs_datasets import ligne
from test_stockage_zfs_topologie import arbre, pool, rapport, vdev


pytestmark = pytest.mark.usefixtures("interdire_commandes_stockage")
_SECTIONS = ("zfs_pools", "zfs_datasets", "zfs_vdevs")
_GUID_MAX = str(2**64 - 1)


def ligne_pool(nom="tank", guid="1"):
    return f"{nom}\t{guid}\t1000\t100\t900\tONLINE\n".encode()


def liens(ressource):
    return {lien["type"]: lien for lien in ressource["relations"]["valeur"]}


def codes(resultat, section):
    return {d["code"] for d in resultat["diagnostics"] if d["section"] == section}


@pytest.fixture
def inventaire(monkeypatch, donnees_stockage, simuler_rapports_zfs):
    monkeypatch.setattr(stockage_blocs, "_collecter_lsblk", lambda: ([donnees_stockage.bloc(size=1000)], None))
    monkeypatch.setattr(stockage_montages, "_collecter_findmnt", lambda: ([], None))
    monkeypatch.setattr(stockage_lvm, "_rapports_lvm", lambda: dict.fromkeys(("pv", "vg", "lv"), ([], None)))

    def collecter(pools=b"", datasets=b"", vdevs=None):
        rapports = (pools, datasets, rapport() if vdevs is None else vdevs)
        simuler_rapports_zfs(tuple({"stdout": valeur} if type(valeur) is bytes else valeur for valeur in rapports))
        return stockage_local.etat_stockage_local()

    return collecter


def test_integration_complete_et_deterministe(inventaire, donnees_stockage):
    noms = "tank/" + "p" * 123
    datasets = [ligne("tank", "8"), ligne(noms, "9"), ligne(noms + "/vol", "10", "volume")]
    disque = vdev("sda", "3", path="/dev/sda", total_space="1000", devid="exemple-prive")
    miroir = vdev("mirror-0", "2", "mirror", "DEGRADED", vdevs=arbre(disque))
    secours = vdev("sdb", "4", etat="AVAIL")
    topologie = [
        pool(enfants=arbre(miroir), spares=arbre(secours)),
        pool("autre", "7", spares=arbre(secours)),
    ]
    pools = [ligne_pool(), ligne_pool("autre", "7")]
    resultat = inventaire(b"".join(pools), b"".join(datasets), rapport(*topologie))
    inverse = inventaire(b"".join(reversed(pools)), b"".join(reversed(datasets)), rapport(*reversed(topologie)))
    assert json.dumps(resultat) == json.dumps(inverse)
    assert resultat["statut"] == "partielle"  # Nom descriptif du zvol au-delà de 128 caractères.
    index = {nom: donnees_stockage.index_section(resultat, nom) for nom in _SECTIONS}

    volume = index["zfs_datasets"]["10"]
    assert liens(volume)["parent_dataset"]["etat"] == "confirmee"
    assert liens(volume)["parent_dataset"]["cible"] == index["zfs_datasets"]["9"]["identite"]
    assert liens(index["zfs_datasets"]["8"]).keys() == {"pool_zfs"}
    feuille = index["zfs_vdevs"]["1:3"]
    assert liens(feuille)["parent_vdev"]["etat"] == "confirmee"
    assert liens(feuille)["parent_vdev"]["cible"] == index["zfs_vdevs"]["1:2"]["identite"]
    assert liens(feuille)["bloc_sous_jacent"]["cible"] == {"reference_native": "1:3"}
    assert liens(feuille)["bloc_sous_jacent"]["etat"] == "non_resolue"

    for section in ("zfs_datasets", "zfs_vdevs"):
        for ressource in index[section].values():
            lien = liens(ressource)["pool_zfs"]
            guid = "7" if ressource["identite"]["identifiant_natif"].startswith("7:") else "1"
            assert lien["etat"] == "declaree"
            assert lien["cible"] == index["zfs_pools"][guid]["identite"]
            assert set(lien["provenance"]) == {"source", "equipement", "methode"}

    assert index["zfs_vdevs"]["1:2"]["sante"]["valeur"] == "degrade"
    assert index["zfs_pools"]["1"]["sante"]["valeur"] == "sain"
    assert feuille["sante"]["valeur"] == "sain" and feuille["capacites"] == {}
    assert volume["sante"]["etat"] == "non_demande"
    capacite = volume["capacites"]["capacite_provisionnee_octets"]
    assert capacite["valeur"] == "256"
    assert capacite["provenance"]["perimetre_mesure"] == {
        "ressource": volume["identite"], "portee": "provisionnement_zvol", "nature": "logique",
    }
    assert capacite["provenance"]["observation"] == "zfs-list-1"
    assert volume["metriques"]["espace_logique_utilise_octets"]["valeur"] == "400"
    assert index["zfs_pools"]["1"]["capacites"]["capacite_disponible_octets"]["valeur"] == "900"
    assert all(rapport_zfs["couverture"] == "complete" for rapport_zfs in
               (resultat["sections"][nom] for nom in _SECTIONS))
    assert "exemple-prive" not in json.dumps(resultat) and "/dev/sda" not in json.dumps(resultat)


@pytest.mark.parametrize("pools,topologie,section_limitee", [
    (ligne_pool(), rapport(pool("nouveau")), None),
    (ligne_pool(), rapport(pool(guid="2")), None),
    (ligne_pool() + ligne_pool("alias"), rapport(pool()), "zfs_pools"),
    (ligne_pool() + ligne_pool(guid="2"), rapport(pool()), "zfs_pools"),
    (ligne_pool(), rapport(pool(), pool("alias")), "zfs_vdevs"),
])
def test_conflits_ne_suppriment_pas_les_donnees_independantes(
    inventaire, donnees_stockage, pools, topologie, section_limitee,
):
    document = json.loads(topologie)
    document["pools"]["intact"] = pool("intact", "5")
    resultat = inventaire(pools + ligne_pool("intact", "5"), ligne() + ligne("intact", "2"),
                          json.dumps(document).encode())
    datasets = donnees_stockage.index_section(resultat, "zfs_datasets")
    assert liens(datasets["1"])["pool_zfs"]["cible"]["reference_native"] == "tank"
    assert liens(datasets["2"])["pool_zfs"]["cible"] == _identite_locale("zfs_pool", "5")
    assert _CONFLIT in codes(resultat, "zfs_pools")
    for identifiant, ressource in donnees_stockage.index_section(resultat, "zfs_vdevs").items():
        lien = liens(ressource)["pool_zfs"]
        assert lien["etat"] == ("declaree" if identifiant == "5:2" else "non_resolue")
    for nom in _SECTIONS:
        assert resultat["sections"][nom]["couverture"] == ("limitee" if nom == section_limitee else "complete")


def test_identite_de_topologie_rejetee_peut_bloquer_un_lien(inventaire, donnees_stockage):
    topologie = json.loads(rapport(pool("tank", "2"), pool("intact", "7")))
    topologie["pools"]["tank"]["name"] = "alias"
    resultat = inventaire(ligne_pool() + ligne_pool("intact", "7"), ligne() + ligne("intact", "2"),
                          json.dumps(topologie).encode())
    ressources = donnees_stockage.index_section(resultat, "zfs_datasets")
    assert liens(ressources["1"])["pool_zfs"]["etat"] == "non_resolue"
    assert liens(ressources["2"])["pool_zfs"]["etat"] == "declaree"
    assert _CONFLIT in codes(resultat, "zfs_vdevs")
    assert resultat["sections"]["zfs_vdevs"]["nombre_rejets"] == 1


def test_assemblage_utilise_le_nom_natif_complet_du_pool(inventaire, donnees_stockage):
    nom = "p" * 239
    resultat = inventaire(ligne_pool(nom), ligne(nom), rapport(pool(nom)))
    index = {section: donnees_stockage.index_section(resultat, section) for section in _SECTIONS}
    assert index["zfs_pools"]["1"]["attributs"]["nom"]["etat"] == "inconnu"
    assert index["zfs_datasets"]["1"]["attributs"]["nom"]["etat"] == "inconnu"
    assert liens(index["zfs_datasets"]["1"])["pool_zfs"]["cible"] == index["zfs_pools"]["1"]["identite"]
    assert liens(index["zfs_vdevs"]["1:2"])["pool_zfs"]["cible"] == index["zfs_pools"]["1"]["identite"]
    assert nom not in json.dumps(resultat)


def test_zfs_indisponible_rend_un_inventaire_linux_complet_partiel(inventaire):
    resultat = inventaire("echec fictif", "echec fictif", "echec fictif")
    assert resultat["statut"] == "partielle"
    assert all(resultat["sections"][nom]["etat"] == "indisponible" for nom in _SECTIONS)
    assert resultat["sections"]["blocs"]["etat"] == "connu"


@pytest.mark.parametrize("pools,topologie,etat,code", [
    (b"", rapport(), "connu", None),
    ({"retour": 1, "stderr": b"zpool: Permission denied"}, rapport(pool()), "indisponible",
     "permissions_insuffisantes"),
    (b"incorrect\n", rapport(pool()), "indisponible", "lignes_rejetees"),
    ({"stderr": b"avertissement"}, rapport(pool()), "inconnu", "avertissement_zpool"),
])
def test_pool_absent_ou_inexploitable(inventaire, donnees_stockage, pools, topologie, etat, code):
    resultat = inventaire(pools, ligne(), topologie)
    assert resultat["sections"]["zfs_pools"]["etat"] == etat
    assert (resultat["sections"]["zfs_pools"]["ressources"] == []) == (etat == "connu")
    if code:
        assert code in codes(resultat, "zfs_pools")
    dataset = donnees_stockage.index_section(resultat, "zfs_datasets")["1"]
    assert liens(dataset)["pool_zfs"]["cible"] == {"type_ressource": "zfs_pool", "reference_native": "tank"}
    for ressource in donnees_stockage.index_section(resultat, "zfs_vdevs").values():
        assert liens(ressource)["pool_zfs"]["cible"] == {"type_ressource": "zfs_pool", "reference_native": "1"}


@pytest.mark.parametrize("topologie,code", [
    (b'{"invalide": true}', "structure_invalide"),
    (rapport(version={"command": "zpool status", "vers_major": 1, "vers_minor": 0}), "format_non_supporte"),
    ({"retour": 1, "stderr": b"zpool: invalid option -j"}, "format_non_supporte"),
])
def test_topologie_indisponible_preserve_le_rapprochement_dataset(inventaire, donnees_stockage, topologie, code):
    resultat = inventaire(ligne_pool(), ligne(), topologie)
    assert resultat["sections"]["zfs_vdevs"]["etat"] == "indisponible"
    assert code in codes(resultat, "zfs_vdevs")
    assert liens(donnees_stockage.index_section(resultat, "zfs_datasets")["1"])["pool_zfs"]["etat"] == "declaree"


def test_guid_zero_et_bornes(inventaire, donnees_stockage):
    pools = ligne_pool("zero", "0") + ligne_pool("maximal", _GUID_MAX) + ligne_pool("horslimite", str(2**64))
    datasets = ligne("zero", "2") + ligne("maximal", "1") + ligne("maximal/zero", "0")
    topologie = rapport(pool("zero", "0"), pool("maximal", _GUID_MAX, arbre(vdev("sda", _GUID_MAX))))
    resultat = inventaire(pools, datasets, topologie)
    index = donnees_stockage.index_section(resultat, "zfs_pools")
    assert set(index) == {"0", _GUID_MAX}
    ressources = donnees_stockage.index_section(resultat, "zfs_datasets")
    assert liens(ressources["0"])["pool_zfs"]["etat"] == "non_resolue"
    assert liens(ressources["2"])["pool_zfs"]["etat"] == "non_resolue"
    assert liens(ressources["1"])["pool_zfs"]["cible"] == index[_GUID_MAX]["identite"]
    feuille = donnees_stockage.index_section(resultat, "zfs_vdevs")[f"{_GUID_MAX}:{_GUID_MAX}"]
    assert liens(feuille)["pool_zfs"]["cible"] == index[_GUID_MAX]["identite"]


@pytest.mark.parametrize("longueur", [128, 129, 255, 256])
def test_limite_reference_dataset_au_niveau_du_contrat(simuler_rapports_zfs, longueur):
    simuler_rapports_zfs(({}, {"stdout": ligne("tank/a/b")}, {"stdout": rapport()}))
    sections, _ = _inventaire_zfs()
    ressource, = sections["zfs_datasets"]["ressources"]
    liens(ressource)["parent_dataset"]["cible"]["reference_native"] = "tank/" + "a" * (longueur - 5)
    ressource["relations"]["valeur"] = [liens(ressource)["parent_dataset"]]
    profil, demande = stockage_local._composer_profil(stockage_zfs_datasets)
    if longueur <= 255:
        resultat = construire_resultat_stockage(profil, dict(stockage_local._PERIMETRE), demande,
                                                 {"zfs_datasets": sections["zfs_datasets"]}, [])
        cible = liens(resultat["sections"]["zfs_datasets"]["ressources"][0])["parent_dataset"]["cible"]
        assert len(cible["reference_native"].encode()) == longueur
    else:
        with pytest.raises(ValueError, match="Identifiant de stockage invalide"):
            construire_resultat_stockage(profil, dict(stockage_local._PERIMETRE), demande,
                                         {"zfs_datasets": sections["zfs_datasets"]}, [])


@pytest.mark.parametrize("section,type_lien,cible", [
    ("zfs_datasets", "parent_dataset", {"reference_native": "tank/enfant"}),
    ("zfs_datasets", "parent_dataset", {"reference_native": "tank/enfant", "type_ressource": "bloc"}),
    ("zfs_datasets", "parent_dataset", {"reference_native": "tank/enfant", "type_ressource": "zfs_filesystem",
                                        "source": "autre_source"}),
    ("zfs_datasets", "parent_dataset", {"reference_native": "/tank/enfant", "type_ressource": "zfs_filesystem"}),
    ("zfs_datasets", "parent_dataset", {"reference_native": "tank//enfant", "type_ressource": "zfs_filesystem"}),
    ("zfs_datasets", "parent_dataset", {"reference_native": "tank/../enfant", "type_ressource": "zfs_filesystem"}),
    ("zfs_datasets", "parent_dataset", {"reference_native": "tank:/enfant", "type_ressource": "zfs_filesystem"}),
    ("zfs_datasets", "parent_dataset", {"reference_native": "tank/enfant %", "type_ressource": "zfs_filesystem"}),
    ("zfs_datasets", "parent_dataset", {"reference_native": "tank/enfant\n", "type_ressource": "zfs_filesystem"}),
    ("zfs_vdevs", "bloc_sous_jacent", {"reference_native": f"1:{2**64}"}),
    ("zfs_vdevs", "bloc_sous_jacent", {"reference_native": "01:2"}),
    ("zfs_vdevs", "bloc_sous_jacent", {"reference_native": "0:2"}),
    ("zfs_vdevs", "pool_zfs", {"reference_native": str(2**64), "type_ressource": "zfs_pool"}),
    ("zfs_vdevs", "pool_zfs", {"reference_native": "01", "type_ressource": "zfs_pool"}),
])
def test_reference_zfs_invalide_ou_falsifiee(simuler_rapports_zfs, section, type_lien, cible):
    topologie = rapport(pool(enfants=arbre(vdev("sda", "2", path="/dev/sda"))))
    simuler_rapports_zfs(({}, {"stdout": ligne("tank/a/b")}, {"stdout": topologie}))
    sections, diagnostics = _inventaire_zfs()
    ressource, = sections[section]["ressources"]
    liens(ressource)[type_lien]["cible"] = cible
    profil, demande = stockage_local._composer_profil(
        stockage_blocs, stockage_zfs, stockage_zfs_datasets, stockage_zfs_topologie,
    )
    profil = replace(profil, cibles_externes={
        "autre_source": (profil.equipement, {"zfs_filesystem": profil.types["zfs_filesystem"].identifiant}),
    })
    sections["blocs"] = {"etat": "non_demande", "ressources": None, "nombre_rejets": 0, "couverture": None}
    demande = {nom: champs for nom, champs in demande.items() if nom != "blocs"}
    with pytest.raises(ValueError, match=r"^(Identifiant|Type de référence) de stockage invalide\.$"):
        construire_resultat_stockage(profil, dict(stockage_local._PERIMETRE), demande, sections, diagnostics)


def test_type_zfs_ne_change_pas_le_format_d_une_relation_linux(monkeypatch, donnees_stockage):
    bloc = donnees_stockage.bloc(genre="part", pkname="absent")
    monkeypatch.setattr(stockage_blocs, "_collecter_lsblk", lambda: ([bloc], None))
    sections, diagnostics = stockage_blocs._inventaire_blocs()
    ressource, = sections["blocs"]["ressources"]
    liens(ressource)["partition_de"]["cible"] = {
        "type_ressource": "zfs_filesystem", "reference_native": "tank/enfant",
    }
    profil, _ = stockage_local._composer_profil(stockage_blocs, stockage_zfs_datasets)
    sections["zfs_datasets"] = {"etat": "non_demande", "ressources": None, "nombre_rejets": 0, "couverture": None}
    with pytest.raises(ValueError, match="Identifiant de stockage invalide"):
        construire_resultat_stockage(profil, dict(stockage_local._PERIMETRE),
                                     stockage_local._DEMANDE_BLOCS, sections, diagnostics)


def test_parent_maximal_et_filtre_de_confidentialite(inventaire, donnees_stockage):
    parent = "tank/" + "p" * 248
    resultat = inventaire(ligne_pool(), ligne(parent + "/x") + ligne("tank/natif:/x/y", "2"))
    index = donnees_stockage.index_section(resultat, "zfs_datasets")
    assert liens(index["1"])["parent_dataset"]["cible"]["reference_native"] == parent
    assert index["1"]["attributs"]["nom"]["etat"] == "inconnu"
    assert liens(index["2"]).keys() == {"pool_zfs"}
    relation = index["2"]["relations"]
    assert relation["etat"] == "connu" and relation["completude"] == "partielle"
    assert relation["provenance"] == stockage_zfs_datasets._ORIGINE
    assert liens(index["2"])["pool_zfs"]["provenance"] == relation["provenance"]
    assert {"section": "zfs_datasets", "code": "parent_dataset_non_representable", "niveau": "limitation",
            "ressource": index["2"]["identite"], "champ": "relations"} in resultat["diagnostics"]
    assert "completude" not in index["1"]["relations"]
    assert "natif:/" not in json.dumps(resultat)


@pytest.mark.parametrize("position", range(3))
def test_residuel_bloque_la_suite_et_permet_une_reprise(simuler_rapports_zfs, position):
    rapports = [{"stdout": ligne_pool()}, {"stdout": ligne()}, {"stdout": rapport(pool())}]
    rapports[position] = {"bloque": True, "delai_flux": True}
    appels, enfants = simuler_rapports_zfs(rapports)
    sections, diagnostics = _inventaire_zfs()
    assert len(appels) == position + 1
    assert {d["section"]: d["code"] for d in diagnostics} == {
        _SECTIONS[position]: "delai_depasse",
        **dict.fromkeys(_SECTIONS[position + 1:], "processus_zfs_residuel"),
    }
    assert all(sections[nom]["etat"] == "connu" for nom in _SECTIONS[:position])
    residuel = enfants[-1]
    assert stockage_processus._PROCESSUS_RESIDUELS == {"zfs": residuel}
    assert residuel.attentes == [0.2]
    assert all(enfant.stdout.ferme and enfant.stderr.ferme for enfant in enfants)
    _, diagnostics = _inventaire_zfs()
    assert len(appels) == position + 1
    assert {d["code"] for d in diagnostics} == {"processus_zfs_residuel"}

    residuel.termine = True
    appels, _ = simuler_rapports_zfs()
    sections, diagnostics = _inventaire_zfs()
    assert diagnostics == [] and len(appels) == 3
    assert all(section["ressources"] == [] for section in sections.values())
    assert stockage_processus._PROCESSUS_RESIDUELS == {}


def test_echec_nettoye_n_interrompt_pas_le_lot(simuler_rapports_zfs):
    appels, enfants = simuler_rapports_zfs(({}, {"stdout": b"x" * (1024 * 1024), "stderr": b"x"},
                                            {"stdout": rapport()}))
    sections, diagnostics = _inventaire_zfs()
    assert len(appels) == 3 and all(enfant.stdout.ferme and enfant.stderr.ferme for enfant in enfants)
    assert diagnostics == [{"section": "zfs_datasets", "code": "sortie_trop_grande"}]
    assert sections["zfs_pools"]["etat"] == sections["zfs_vdevs"]["etat"] == "connu"
    assert stockage_processus._PROCESSUS_RESIDUELS == {}


def test_le_verrou_couvre_les_intervalles_entre_commandes(monkeypatch, simuler_rapports_zfs):
    appels, _ = simuler_rapports_zfs()
    deuxieme = Event()
    reprendre = Event()
    collecter = stockage_zfs_datasets._collecter_sous_verrou

    def suspendre():
        deuxieme.set()
        assert reprendre.wait(5)
        return collecter()

    monkeypatch.setattr(stockage_zfs_datasets, "_collecter_sous_verrou", suspendre)
    with ThreadPoolExecutor(max_workers=1) as pool_threads:
        collecte = pool_threads.submit(_inventaire_zfs)
        try:
            assert deuxieme.wait(5)
            assert len(appels) == 1
            assert stockage_zfs_topologie._collecter_topologie_zfs() == (None, "collecte_zfs_en_cours")
            sections, diagnostics = _inventaire_zfs()
            assert len(appels) == 1
            assert all(section["etat"] == "indisponible" for section in sections.values())
            assert {d["code"] for d in diagnostics} == {"collecte_zfs_en_cours"}
            for verrou in (stockage_processus._VERROU_LSBLK, stockage_processus._VERROU_FINDMNT,
                           stockage_processus._VERROU_LVM, stockage_processus._VERROU_MESURES):
                assert verrou.acquire(blocking=False)
                verrou.release()
        finally:
            reprendre.set()
        assert collecte.result(timeout=5)[1] == []
    assert len(appels) == 3


def test_liberation_du_verrou_apres_exception(simuler_rapports_zfs):
    simuler_rapports_zfs(({}, RuntimeError("interruption fictive"), {}))
    with pytest.raises(RuntimeError, match="interruption fictive"):
        _inventaire_zfs()
    appels, _ = simuler_rapports_zfs()
    assert _inventaire_zfs()[1] == []
    assert len(appels) == 3


@pytest.mark.parametrize("ligne_rejetee,ambigu", [
    (b"tank\t2\t1000\t100\t900\tONLINE\textra\n", True),
    (b"autre-indice\t001\t1000\t100\t900\tONLINE\textra\n", True),
    (b"tank\tGUID_INVALIDE\t1000\t100\t900\tONLINE\n", True),
    (b"/nom-invalide\t1\t1000\t100\t900\tONLINE\n", True),
    (b"tank\t2\t1000\t\xff\t900\tONLINE\n", True),
    (b"/nom-invalide\tGUID_INVALIDE\textra\n", False),
    (b"tank\n", True),
    (b"/nom-invalide\n", False),
    (b"nom-isole\n", False),
])
def test_indices_pool_rejetes_bloquent_seulement_les_cibles_concernees(
    inventaire, donnees_stockage, ligne_rejetee, ambigu,
):
    resultat = inventaire(
        ligne_pool() + ligne_pool("intact", "7") + ligne_rejetee,
        ligne("tank", "8") + ligne("intact", "9"),
        rapport(pool(), pool("intact", "7")),
    )
    attendu = "non_resolue" if ambigu else "declaree"
    for section, concerne, independant in (("zfs_datasets", "8", "9"), ("zfs_vdevs", "1:2", "7:2")):
        index = donnees_stockage.index_section(resultat, section)
        assert liens(index[concerne])["pool_zfs"]["etat"] == attendu
        assert liens(index[independant])["pool_zfs"]["cible"] == _identite_locale("zfs_pool", "7")
    assert set(donnees_stockage.index_section(resultat, "zfs_pools")) == {"1", "7"}
    assert resultat["sections"]["zfs_pools"]["nombre_rejets"] == 1
    assert resultat["sections"]["zfs_vdevs"]["nombre_rejets"] == 0
    assert (_CONFLIT in codes(resultat, "zfs_pools")) == ambigu
    assert all(texte not in json.dumps(resultat) for texte in ("autre-indice", "GUID_INVALIDE", "/nom-invalide", "nom-isole"))


@pytest.mark.parametrize("cle,entree,ambigu", [
    ("tank", {"name": "tank", "guid": {"invalide": 1}}, True),
    ("tank", None, True),
    ("/cle-rejetee", {"name": None, "guid": "1"}, True),
    ("/cle-rejetee", {"name": "tank", "guid": None}, True),
    ("/cle-rejetee", {"name": None, "guid": None}, False),
])
def test_indices_topologiques_partiels_avant_indexation(inventaire, donnees_stockage, cle, entree, ambigu):
    document = json.loads(rapport(pool("intact", "7")))
    document["pools"][cle] = entree
    resultat = inventaire(ligne_pool() + ligne_pool("intact", "7"), ligne() + ligne("intact", "2"),
                          json.dumps(document).encode())
    index = donnees_stockage.index_section(resultat, "zfs_datasets")
    assert liens(index["1"])["pool_zfs"]["etat"] == ("non_resolue" if ambigu else "declaree")
    assert liens(index["2"])["pool_zfs"]["etat"] == "declaree"
    assert set(donnees_stockage.index_section(resultat, "zfs_vdevs")) == {"7:2"}
    assert resultat["sections"]["zfs_vdevs"]["nombre_rejets"] == 1
    assert resultat["sections"]["zfs_pools"]["nombre_rejets"] == 0
    assert (_CONFLIT in codes(resultat, "zfs_vdevs")) == ambigu
    assert "/cle-rejetee" not in json.dumps(resultat)


def test_lien_pool_preserve_une_completude_preexistante():
    sections, _, _ = stockage_zfs_datasets._projeter_rapport(ligne() + ligne("tank/enfant", "2"), None)
    _, enfant = sections["zfs_datasets"]["ressources"]
    enfant["relations"]["completude"] = "partielle"
    provenance = enfant["relations"]["provenance"]
    parent, = enfant["relations"]["valeur"]
    _ajouter_lien_pool(enfant, _identite_locale("zfs_pool", "3"), "tank", provenance)
    resultat = enfant["relations"]
    assert resultat["etat"] == "connu" and resultat["completude"] == "partielle"
    assert resultat["provenance"] == provenance
    assert liens(enfant)["parent_dataset"] == parent
    assert parent["provenance"]["preuve"] == "hierarchie_meme_rapport"


@pytest.mark.parametrize("format_natif,borne", [
    (stockage_zfs_datasets._REFERENCE_DATASET, "tank/" + "p" * 250),
    (stockage_zfs._NOM_POOL, "p" * 239),
    (stockage_zfs._GUID, _GUID_MAX),
    (stockage_zfs_topologie._FORMAT_VDEV, f"{_GUID_MAX}:{_GUID_MAX}"),
])
def test_format_natif_borne_avant_validation_specialisee(format_natif, borne):
    assert len(borne) == format_natif.maximum and format_natif.accepte(borne)
    appels = []

    def valider(reference):
        appels.append(reference)
        return True

    format_instrumente = replace(format_natif, valide=valider)
    for valeur in (None, 42, [borne], borne.encode(), borne + "0", "x" * 100_000):
        assert not format_instrumente.accepte(valeur)
    assert appels == []
    assert format_instrumente.accepte(borne)
    assert appels == [borne]
