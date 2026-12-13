import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from labpilot.stockage.stockage_contrats import CAPACITE_MAX, _valeur_attribut
from labpilot.stockage.truenas import etat_stockage_truenas, transport
from labpilot.stockage.truenas.api import LECTURES_2510, verifier_appel
from labpilot.stockage.truenas.normalisation import LIBRE, PROVISION, TOTAL, UTILISE


def prop(n):
    return {"rawvalue": str(n), "parsed": n}


@pytest.fixture
def api(monkeypatch):
    enfant = {"type": "DISK", "disk": "sda", "status": "ONLINE", "path": "/dev/prive", "children": []}
    racine = {"type": "MIRROR", "status": "ONLINE", "children": [enfant, {**enfant, "disk": "sdb"}]}
    dataset = {"type": "FILESYSTEM", "pool": "prive", "id": "prive/donnees",
               "quota": prop(1000), "refquota": {"rawvalue": "0", "parsed": None},
               "used": prop(12), "available": prop(15), "compression": {"value": "LZ4"},
               "compressratio": {"rawvalue": "1.25", "value": "1.25x"}}
    donnees = {
        "auth.login_ex": {"response_type": "SUCCESS", "user_info": None},
        "system.version": "TrueNAS-25.10.7",
        "pool.query": [{"id": 1, "name": "prive", "status": "ONLINE", "healthy": True, "warning": False,
                        "size": 2**60, "allocated": 20, "free": 2**60 - 20, "topology": {"data": [racine]},
                        "scan": {"function": "SCRUB", "state": "FINISHED", "errors": 0,
                                 "start_time": {"$date": 1700000000000}, "end_time": "2023-11-15T01:00:00Z"}}],
        "disk.query": [{"name": "sda", "serial": "prive", "size": 2**60 + 1, "type": "HDD"}],
        "pool.dataset.query": [dataset, {**dataset, "type": "VOLUME", "id": "prive/vol", "volsize": prop(10)}],
        "pool.snapshot.query": [{"id": "prive/vol@snap", "dataset": "prive/vol", "properties": {"used": prop(0)}}],
        "pool.scrub.query": [{"id": 10, "pool": 1, "enabled": True}],
        "replication.query": [{"id": 12, "enabled": False, "ssh_credentials": "prive",
                               "state": {"state": "FINISHED", "datetime": "2025-01-01T01:00:00+01:00",
                                         "last_snapshot": "prive"}}],
    }
    trace = SimpleNamespace(donnees=donnees, appels=[], ferme=False)

    def echanger(methode, params):
        verifier_appel(methode, params, len(trace.appels))
        trace.appels.append(methode)
        reponse = donnees[methode]
        if isinstance(reponse, Exception):
            raise reponse
        return reponse

    trace.echanger = echanger

    @contextmanager
    def ouvrir(configuration):
        try:
            yield trace
        finally:
            trace.ferme = True

    monkeypatch.setattr(transport, "ouvrir", ouvrir)
    return trace


def premiere(resultat, section):
    return resultat["sections"][section]["ressources"][0]


def codes(resultat):
    return {d["code"] for d in resultat["diagnostics"]}


def test_inventaire_complet_sans_agregation(api):
    resultat = etat_stockage_truenas()
    assert api.ferme and api.appels == list(api.donnees)
    assert resultat["statut"] == "complete" and resultat["diagnostics"] == []
    assert set(resultat) == {"statut", "sections", "diagnostics", "perimetre"}
    assert len(resultat["sections"]) == 9
    pool = premiere(resultat, "pools")
    assert pool["sante"]["valeur"] == "sain"
    assert pool["capacites"][TOTAL]["valeur"] == str(2**60)
    assert pool["capacites"][UTILISE]["valeur"] == "20"
    assert pool["capacites"][LIBRE]["valeur"] == str(2**60 - 20)
    vdevs = resultat["sections"]["vdevs"]["ressources"]
    assert len(vdevs) == 3 and vdevs[0]["attributs"]["type_vdev"]["valeur"] == "MIRROR"
    assert vdevs[1]["relations"]["valeur"][0]["cible"] == vdevs[0]["identite"]
    disque = premiere(resultat, "disques")
    assert disque["etat_natif"]["valeur"] == "ONLINE"
    capacite = disque["capacites"][TOTAL]
    assert capacite["valeur"] == str(2**60 + 1)
    assert capacite["provenance"]["perimetre_mesure"]["nature"] == "logique"
    dataset = premiere(resultat, "datasets")
    assert dataset["metriques"]["quota_octets"]["valeur"] == {"mode": "borne", "octets": "1000"}
    assert dataset["metriques"]["quota_reference_octets"]["valeur"] == {"mode": "illimite"}
    assert dataset["metriques"]["ratio_compression_rapporte"]["valeur"] == 12500
    assert dataset["attributs"]["compression"]["valeur"] == "lz4"
    zvol = premiere(resultat, "zvols")
    assert zvol["capacites"][PROVISION]["valeur"] == "10"
    assert zvol["capacites"][UTILISE]["valeur"] == "12"
    snap = premiere(resultat, "snapshots")
    assert snap["capacites"][UTILISE]["valeur"] == "0"
    assert snap["relations"]["valeur"][0]["cible"] == zvol["identite"]
    scrub = premiere(resultat, "scrubs")
    assert scrub["metriques"]["nombre_erreurs"]["valeur"] == "0"
    assert scrub["attributs"]["debut_utc"]["valeur"] == "2023-11-14T22:13:20.000000Z"
    assert premiere(resultat, "taches_scrub")["etat_administratif"]["valeur"] == "active"
    replication = premiere(resultat, "replications")
    assert replication["etat_administratif"]["valeur"] == "desactive"
    assert replication["attributs"]["date_etat_utc"]["valeur"] == "2025-01-01T00:00:00.000000Z"
    for marqueur in ("prive", "cle-fictive", "lecture-fictive", "sda", "/dev/", "serial", "ssh_credentials"):
        assert marqueur not in json.dumps(resultat)


@pytest.mark.parametrize("version", [
    *(f"TrueNAS-25.10.{n}" for n in range(8)), "TrueNAS-SCALE-25.10.5",
    "TrueNAS-25.10.0.1", "TrueNAS-25.10.2.1", "TrueNAS-25.10.3.1",
])
def test_correctifs_et_champs_additifs(api, version):
    api.donnees["system.version"] = version
    for lecture in LECTURES_2510:
        api.donnees[lecture.methode][0]["inattendu"] = {"chemin": "/prive"}
    resultat = etat_stockage_truenas()
    assert resultat["statut"] == "complete" and "prive" not in json.dumps(resultat)


@pytest.mark.parametrize("version", [None, 25.10, {}, "TrueNAS-25.10.7.1", "TrueNAS-25.10.99",
                                     "TrueNAS-25.10-RC.1", "TrueNAS-25.04.1", "TrueNAS-26.0"])
def test_version_non_qualifiee(api, version):
    api.donnees["system.version"] = version
    resultat = etat_stockage_truenas()
    assert api.ferme and api.appels == ["auth.login_ex", "system.version"]
    assert resultat["statut"] == "indisponible" and "version_non_qualifiee" in codes(resultat)


@pytest.mark.parametrize("reponse", [True, None, {"response_type": "OTP_REQUIRED"}, transport.Echec("erreur_rpc")])
def test_authentification_refusee(api, reponse):
    api.donnees["auth.login_ex"] = reponse
    resultat = etat_stockage_truenas()
    assert api.ferme and api.appels == ["auth.login_ex"] and "authentification" in codes(resultat)


@pytest.mark.parametrize("erreur", ["methode_indisponible", "erreur_rpc"])
def test_erreur_rpc_isolee(api, erreur):
    api.donnees["pool.dataset.query"] = transport.Echec(erreur)
    resultat = etat_stockage_truenas()
    assert resultat["statut"] == "partielle" and erreur in codes(resultat)
    assert resultat["sections"]["zvols"]["ressources"] is None
    assert premiere(resultat, "snapshots")["capacites"][UTILISE]["valeur"] == "0"
    assert premiere(resultat, "replications")["etat_natif"]["valeur"] == "FINISHED"


def test_interruption_terminale(api):
    api.donnees["disk.query"] = transport.Echec("protocole_invalide")
    resultat = etat_stockage_truenas()
    assert api.ferme and len(api.appels) == 4 and resultat["statut"] == "partielle"
    assert premiere(resultat, "pools")["capacites"][TOTAL]["valeur"] == str(2**60)
    assert {"protocole_invalide", "collecte_interrompue"} <= codes(resultat)


@pytest.mark.parametrize("valeur", [True, None, "20", -1, 0.5, CAPACITE_MAX + 1, {}, []])
def test_mesure_invalide_independante(api, valeur):
    api.donnees["pool.query"][0]["allocated"] = valeur
    resultat = etat_stockage_truenas()
    mesures = premiere(resultat, "pools")["capacites"]
    assert resultat["statut"] == "partielle" and mesures[UTILISE]["etat"] == "inconnu"
    assert mesures[TOTAL]["valeur"] == str(2**60) and mesures[LIBRE]["valeur"] == str(2**60 - 20)


def test_contradiction_et_doublons(api):
    api.donnees["pool.query"][0]["allocated"] = 2**60 + 1
    api.donnees["disk.query"] *= 2
    resultat = etat_stockage_truenas()
    assert {"capacites_incoherentes", "identifiant_duplique"} <= codes(resultat)
    assert resultat["sections"]["disques"]["nombre_rejets"] == 2
    assert resultat["sections"]["disques"]["ressources"] is None
    mesures = premiere(resultat, "pools")["capacites"]
    assert mesures[TOTAL]["valeur"] is None and mesures[UTILISE]["valeur"] is None
    assert mesures[LIBRE]["valeur"] == str(2**60 - 20)


def test_limites_et_profondeur(api):
    api.donnees["pool.snapshot.query"] = [{"id": f"prive/vol@{i}", "dataset": "prive/vol",
                                          "properties": {"used": prop(1)}} for i in range(513)]
    racine = api.donnees["pool.query"][0]["topology"]["data"][0]
    racine["children"] = [racine]
    resultat = etat_stockage_truenas()
    assert "limite_collecte" in codes(resultat) and len(resultat["sections"]["vdevs"]["ressources"]) == 9
    assert len(resultat["sections"]["snapshots"]["ressources"]) == 512


def test_reponse_malformee_et_informations_inconnues(api):
    api.donnees["replication.query"] = {"prive": 1}
    api.donnees["pool.dataset.query"][0].update(used={"parsed": 5, "rawvalue": "6"}, compression={"value": "/prive"})
    api.donnees["pool.query"][0].update(scan={"function": "RESILVER"}, topology=None)
    resultat = etat_stockage_truenas()
    assert {"structure_invalide", "topologie_inconnue"} <= codes(resultat)
    assert premiere(resultat, "datasets")["capacites"][UTILISE]["etat"] == "inconnu"
    assert premiere(resultat, "disques")["etat_natif"]["etat"] == "inconnu"
    assert premiere(resultat, "scrubs")["etat_natif"]["etat"] == "non_applicable"
    assert "prive" not in json.dumps(resultat)


@pytest.mark.parametrize("valeur", ["2026-02-30T00:00:00Z", "prive", "2026-01-01", 0])
def test_contrat_horodatage_strict(valeur):
    with pytest.raises(ValueError, match="Horodatage"):
        _valeur_attribut("fin_utc", valeur, {}, {})


def test_doublon_sentinelle_disque(api):
    disque = api.donnees["disk.query"][0]
    api.donnees["disk.query"] = [disque, *({**disque, "name": f"d{i}"} for i in range(127)), disque]
    resultat = etat_stockage_truenas()
    assert {"limite_collecte", "identifiant_duplique"} <= codes(resultat)
    disques = resultat["sections"]["disques"]
    assert len(disques["ressources"]) == 127 and disques["nombre_rejets"] == 1
    assert premiere(resultat, "pools")["sante"]["valeur"] == "sain"


@pytest.mark.parametrize("cause", ["pool_tronque", "doublon", "vdev_tronque", "invalide", "sans_nom"])
def test_topologie_incomplete_preserve_disque_sans_attribution(api, cause):
    pools = api.donnees["pool.query"]
    racine = pools[0]["topology"]["data"][0]
    if cause in ("pool_tronque", "doublon"):
        pools.extend({**pools[0], "id": i, "name": f"p{i}", "topology": {"data": [
            {"type": "DISK", "disk": f"d{i}", "status": "ONLINE"}]}} for i in range(2, 33))
        pools.append({**pools[-1], "id": 32 if cause == "doublon" else 33})
    elif cause == "vdev_tronque":
        racine["children"].append({"type": "MIRROR", "children": [{}] * 257})
    elif cause == "invalide":
        racine["children"].append(None)
    else:
        del racine["children"][1]["disk"]
    resultat = etat_stockage_truenas()
    assert resultat["statut"] == "partielle"
    disque = premiere(resultat, "disques")
    assert disque["relations"]["etat"] == disque["etat_natif"]["etat"] == "inconnu"
    assert disque["capacites"][TOTAL]["valeur"] == str(2**60 + 1)
    assert premiere(resultat, "vdevs")["etat_natif"]["valeur"] == "ONLINE"
    if cause == "doublon":
        assert "identifiant_duplique" in codes(resultat)
