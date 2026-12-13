"""Contrat public des tâches vzdump, transport exclusivement simulé."""

import json
from dataclasses import replace
from unittest.mock import Mock

import pytest

from labpilot.proxmox.proxmox_http import ErreurProxmox
from labpilot.stockage.proxmox import collecte, inventaire_taches_sauvegarde_proxmox, sauvegardes


@pytest.fixture(autouse=True)
def api(monkeypatch, interdire_commandes_stockage):
    def interdit(*args, **kwargs):
        pytest.fail("Transport réel interdit.")

    monkeypatch.setattr(collecte, "TransportProxmox", interdit)
    client = Mock(spec_set=["lire_donnees"])
    monkeypatch.setattr(collecte, "_transport", lambda: client)
    return client.lire_donnees


def lire(api, *lignes):
    api.return_value = list(lignes)
    resultat = inventaire_taches_sauvegarde_proxmox()
    api.assert_called_once_with("/api2/json/cluster/backup", methode="GET")
    return resultat, resultat["sections"]["taches"]["ressources"]


def codes(resultat):
    return {d["code"] for d in resultat["diagnostics"]}


def test_inventaire_declarations(api):
    resultat, taches = lire(api, {
        "id": "backup-a1", "enabled": 0, "node": "pve-1", "storage": "local",
        "schedule": "mon..fri 03:15", "next-run": 1900000000, "mode": "snapshot",
        "compress": "zstd", "prune-backups": {"keep-last": 2, "keep-daily": 0},
        "remove": 1, "vmid": "105,100;102 103", "comment": "prive", "mailto": "prive",
        "dumpdir": "/prive", "script": "/prive", "password": "prive",
    }, {"id": "backup-b", "enabled": True, "all": True})
    assert resultat["statut"] == "complete"
    assert [r["identite"]["identifiant_natif"] for r in taches] == ["backup-a1", "backup-b"]
    assert taches[0]["etat_administratif"]["valeur"] == "desactive"
    assert taches[1]["etat_administratif"]["valeur"] == "active"
    champs = {k: v["valeur"] for k, v in taches[0]["attributs"].items()}
    assert champs == {
        "noeud": "pve-1", "stockage": "local", "planification": "mon..fri 03:15",
        "prochaine_execution_unix": 1900000000, "mode": "snapshot", "compression_sauvegarde": "zstd",
        "retention": {"keep-last": 2, "keep-daily": 0}, "elagage": True,
        "selection": "liste", "invites": [100, 102, 103, 105], "pool": None, "tous": None, "exclusions": None,
    }
    assert "prive" not in json.dumps(resultat)
    assert taches[0]["capacites"] == {} and taches[0]["relations"]["etat"] == "non_demande"


@pytest.mark.parametrize("options,selection,champ,valeur", [
    ({"all": 1}, "toutes", "tous", True),
    ({"vmid": "100", "all": False}, "liste", "invites", [100]),
    ({"exclude": "101,100"}, "exclusions", "exclusions", [100, 101]),
    ({"all": True, "exclude": "999999999"}, "exclusions", "exclusions", [999999999]),
    ({"pool": "services/test"}, "pool", "pool", "services/test"),
])
def test_selections(api, options, selection, champ, valeur):
    resultat, taches = lire(api, {"id": "job", **options})
    attributs = taches[0]["attributs"]
    assert attributs["selection"]["valeur"] == selection
    assert attributs[champ]["valeur"] == valeur
    assert taches[0]["etat_administratif"]["etat"] == "inconnu"
    assert "champ_absent" in codes(resultat)
    for cle in ("mode", "planification", "prochaine_execution_unix", "compression_sauvegarde", "retention"):
        assert attributs[cle]["etat"] == "inconnu"


@pytest.mark.parametrize("options", [
    {"vmid": "100", "all": 1}, {"vmid": "100", "exclude": "200"},
    {"pool": "test", "vmid": "100"}, {"pool": "test", "all": True}, {"pool": "test", "exclude": "100"},
])
def test_selection_ambigue(api, options):
    resultat, taches = lire(api, {"id": "job", **options})
    assert resultat["statut"] == "partielle" and "selection_ambigue" in codes(resultat)
    attributs = taches[0]["attributs"]
    assert attributs["selection"]["etat"] == "inconnu"
    if "vmid" in options:
        assert attributs["invites"]["valeur"] == [100]


@pytest.mark.parametrize("options", [
    {}, {"all": 0}, {"all": 2}, {"all": 1, "exclude": None}, {"all": 1, "exclude": "100,xx"},
    {"vmid": []}, {"vmid": "099"}, {"vmid": "100,100"}, {"vmid": "1000000000"},
    {"pool": "../prive"}, {"pool": {}}, {"vmid": "1" * 65537},
    {"vmid": ",".join(map(str, range(100, 4197)))},
])
def test_selection_incomplete_sans_elargissement(api, options):
    resultat, taches = lire(api, {"id": "job", "storage": "local", **options})
    assert "selection_incomplete" in codes(resultat)
    assert taches[0]["attributs"]["selection"]["valeur"] is None
    assert taches[0]["attributs"]["stockage"]["valeur"] == "local"


def test_anomalies_independantes(api):
    resultat, taches = lire(api, {
        "id": "job", "vmid": "101", "node": None, "mode": "futur", "compress": [],
        "enabled": "1", "next-run": True, "schedule": "daily", "prune-backups": {"keep-last": 3, "keep-daily": -2},
    })
    diagnostics = {d["champ"]: d["code"] for d in resultat["diagnostics"] if "champ" in d}
    assert diagnostics["attributs.stockage"] == "champ_absent"
    assert diagnostics["attributs.noeud"] == "champ_nul"
    assert diagnostics["attributs.mode"] == "valeur_inconnue"
    assert diagnostics["etat_administratif"] == diagnostics["attributs.prochaine_execution_unix"] == "champ_invalide"
    assert diagnostics["attributs.compression_sauvegarde"] == "champ_invalide"
    assert diagnostics["attributs.retention"] == "retention_incomplete"
    assert taches[0]["attributs"]["retention"]["valeur"] == {"keep-last": 3}
    assert taches[0]["attributs"]["planification"]["valeur"] == "daily"


@pytest.mark.parametrize("retention", ["keep-last=1", {}, {"keep-all": 1, "keep-last": 3}, {"keep-last": False}])
def test_retention_invalide(api, retention):
    resultat, taches = lire(api, {"id": "job", "all": True, "prune-backups": retention})
    assert "champ_invalide" in codes(resultat)
    assert taches[0]["attributs"]["retention"]["etat"] == "inconnu"


@pytest.mark.parametrize("compression", ["0", "1", "gzip", "lzo", "zstd"])
def test_compression_et_conservation(api, compression):
    resultat, taches = lire(api, {"id": "job", "all": 1, "compress": compression, "prune-backups": {"keep-all": 1}})
    assert resultat["statut"] == "complete"
    assert taches[0]["attributs"]["compression_sauvegarde"]["valeur"] == compression
    assert taches[0]["attributs"]["retention"]["valeur"] == {"keep-all": True}


def test_doublons_et_lignes_rejetees(api):
    resultat, taches = lire(api, None, {}, {"id": "/prive"}, {"id": "aa"}, {"id": "aa"}, {"id": "bb", "all": 1})
    assert [t["identite"]["identifiant_natif"] for t in taches] == ["bb"]
    assert resultat["sections"]["taches"]["nombre_rejets"] == 5
    assert {"identifiant_duplique", "lignes_rejetees", "couverture_limitee"} <= codes(resultat)


@pytest.mark.parametrize("lignes,statut", [([], "complete"), ([None], "indisponible"), (None, "indisponible"),
                                          ({}, "indisponible"), ([{}] * 257, "indisponible")])
def test_structure_et_limite(api, lignes, statut):
    api.return_value = lignes
    resultat = inventaire_taches_sauvegarde_proxmox()
    assert resultat["statut"] == statut
    if lignes and len(lignes) > 256:
        assert "limite_collecte" in codes(resultat)


@pytest.mark.parametrize("code", ["permissions", "authentification", "tls", "connexion", "redirection", "json_invalide"])
def test_transport(api, code):
    api.side_effect = ErreurProxmox(code)
    resultat, taches = lire(api)
    assert taches is None and resultat["statut"] == "indisponible" and code in codes(resultat)


@pytest.mark.parametrize("expression", ["mon..fri", "*/5", "mon,wed 8..17,22:0/15", "semi-annually"])
def test_calendrier_declare(api, expression):
    _, taches = lire(api, {"id": "job", "all": True, "schedule": expression})
    assert taches[0]["attributs"]["planification"]["valeur"] == expression
    assert taches[0]["attributs"]["prochaine_execution_unix"]["etat"] == "inconnu"


@pytest.mark.parametrize("expression", ["prive", "/prive", "", "1" * 129, True])
def test_calendrier_invalide(api, expression):
    resultat, taches = lire(api, {"id": "job", "all": True, "schedule": expression, "next-run": 1000})
    assert taches[0]["attributs"]["planification"]["etat"] == "inconnu"
    assert taches[0]["attributs"]["prochaine_execution_unix"]["valeur"] == 1000
    assert "prive" not in json.dumps(resultat)


def test_extension_reservee():
    with pytest.raises(ValueError, match="réservés"):
        replace(sauvegardes._PROFIL, source="linux")


@pytest.mark.parametrize("valeur", ["0", "2", str(2**53 - 1), 2**53 - 1])
def test_compteur_retention_exact(api, valeur):
    resultat, taches = lire(api, {"id": "job", "all": 1, "prune-backups": {"keep-weekly": valeur}})
    assert resultat["statut"] == "complete"
    compteur = taches[0]["attributs"]["retention"]["valeur"]["keep-weekly"]
    assert type(compteur) is int and compteur == int(valeur)


@pytest.mark.parametrize("valeur", [
    False, True, None, -1, 2.0, 2**53, str(2**53), "9" * 5000,
    "", "02", "00", "-1", "-0", "+2", " 2", "2 ", "2\n", "2.0", "2e0", "2_0", "２",
])
def test_compteur_invalide_preserve_regle_independante(api, valeur):
    resultat, taches = lire(api, {"id": "job", "all": 1,
                                 "prune-backups": {"keep-weekly": valeur, "keep-last": "3"}})
    assert resultat["statut"] == "partielle" and "retention_incomplete" in codes(resultat)
    assert taches[0]["attributs"]["retention"]["valeur"] == {"keep-last": 3}


@pytest.mark.parametrize("options", [{}, {"all": True}, {"all": 1}, {"all": False}, {"all": 0}])
def test_exclusions_et_activation_de_tous(api, options):
    resultat, taches = lire(api, {"id": "job", "exclude": "101,102", **options})
    champs = taches[0]["attributs"]
    assert champs["exclusions"]["valeur"] == [101, 102]
    if "all" not in options:
        assert champs["tous"]["etat"] == "inconnu"
    else:
        assert champs["tous"]["valeur"] is bool(options["all"])
    if options.get("all", True):
        assert resultat["statut"] == "complete"
        assert champs["selection"]["valeur"] == "exclusions"
    else:
        assert resultat["statut"] == "partielle" and "selection_ambigue" in codes(resultat)
        assert champs["selection"]["etat"] == "inconnu" and champs["selection"]["valeur"] is None


@pytest.mark.parametrize("valeur", [False, True, 0, 1])
def test_keep_all_et_compression_desactivee(api, valeur):
    resultat, taches = lire(api, {"id": "job", "all": 1, "compress": "0", "prune-backups": {"keep-all": valeur}})
    assert resultat["statut"] == "complete"
    champs = taches[0]["attributs"]
    assert champs["retention"]["valeur"]["keep-all"] is bool(valeur)
    assert champs["compression_sauvegarde"]["valeur"] == "0"


def test_compteurs_textuels_ne_modifient_pas_les_autres_types(api):
    resultat, taches = lire(api, {"id": "job", "all": 1, "compress": False, "prune-backups": {"keep-all": "1"}})
    assert resultat["statut"] == "partielle"
    champs = taches[0]["attributs"]
    assert champs["retention"]["etat"] == champs["compression_sauvegarde"]["etat"] == "inconnu"
