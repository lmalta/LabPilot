"""Inventaire de contenu PVE, entièrement simulé."""

import json
import re
from dataclasses import replace
from unittest.mock import Mock

import pytest

from labpilot.proxmox import proxmox_http
from labpilot.proxmox.proxmox_http import ErreurProxmox
from labpilot.stockage.proxmox import (
    archives, assemblage_archives, collecte, collecte_archives, inventaire_sauvegardes_proxmox,
)


LOCAL = {"storage": "local", "content": "iso,backup", "type": "dir"}
PARTAGE = {**LOCAL, "shared": 1, "type": "nfs"}
NOEUDS = [{"node": nom, "status": "online"} for nom in ("pve2", "pve1")]
FICHIER = {"volid": "local:backup/vzdump-qemu-100-prive.vma.zst", "format": "vma.zst",
           "vmid": 100, "ctime": 1712345678, "size": 2**60 + 1, "protected": 0, "subtype": "qemu"}
PBS = {"volid": "depot:backup/ct/101/2026-01-01T00:00:00Z", "format": "pbs-ct", "vmid": 101,
       "subtype": "lxc", "content": "backup", "size": 1, "encrypted": "af" * 32,
       "verification": {"state": "ok", "upid": "prive"}, "protected": 1}


@pytest.fixture(autouse=True)
def api(monkeypatch, interdire_commandes_stockage):
    def interdit(*args, **kwargs):
        pytest.fail("Aucun transport réel")

    monkeypatch.setattr(collecte, "TransportProxmox", interdit)
    client = Mock(spec_set=["lire_donnees"])
    monkeypatch.setattr(collecte, "_transport", lambda: client)
    yield client.lire_donnees
    appels = client.lire_donnees.call_args_list
    assert len(appels) <= 34
    for appel in appels:
        assert appel.kwargs["methode"] == "GET"
        assert appel.kwargs["budget"] is appels[0].kwargs["budget"]


def lire(api, *contenus, stockages=None, noeuds=NOEUDS):
    api.side_effect = [[LOCAL] if stockages is None else stockages, noeuds, *contenus]
    return inventaire_sauvegardes_proxmox(True)


def ressources(resultat, section="sauvegardes"):
    return resultat["sections"][section]["ressources"]


def consultations(resultat):
    return ressources(resultat, "destinations")[0]["attributs"]["consultations"]["valeur"]


def codes(resultat):
    return {d["code"] for d in resultat["diagnostics"]}


def chemins(api):
    return [appel.args[0] for appel in api.call_args_list]


@pytest.mark.parametrize("valeur", [1, 0, "true", None, [], {}])
def test_autorisation_stricte(api, monkeypatch, valeur):
    monkeypatch.setattr(collecte, "_transport", lambda: pytest.fail("Accès prématuré"))
    with pytest.raises(ValueError):
        inventaire_sauvegardes_proxmox(valeur)


def test_decouverte_seule(api):
    api.side_effect = [[LOCAL, {**LOCAL, "storage": "images", "content": "images"}], NOEUDS]
    resultat = inventaire_sauvegardes_proxmox()
    assert chemins(api) == ["/api2/json/storage", "/api2/json/nodes"]
    assert len(ressources(resultat, "destinations")) == 1
    assert consultations(resultat) == dict.fromkeys(("pve1", "pve2"), "activation_non_autorisee")
    assert ressources(resultat) is None and resultat["statut"] == "partielle"
    assert {"activation_non_autorisee", "contenu_non_interroge"} <= codes(resultat)


def test_local_et_identites(api):
    autre = {**FICHIER, "volid": "local:backup/autre.vma.zst"}
    resultat = lire(api, [FICHIER, autre], [FICHIER])
    assert chemins(api)[2:] == [f"/api2/json/nodes/{n}/storage/local/content?content=backup" for n in ("pve1", "pve2")]
    assert resultat["statut"] == "complete"
    ids = {r["identite"]["identifiant_natif"] for r in ressources(resultat)}
    assert len(ids) == 3 and all(re.fullmatch("[a-f0-9]{64}", i) for i in ids)
    for r in ressources(resultat):
        assert r["capacites"] == {}
        assert r["attributs"]["taille_rapportee_octets"]["valeur"] == str(2**60 + 1)
        assert r["attributs"]["protegee"]["valeur"] is False
        assert r["relations"]["valeur"][0]["cible"] == ressources(resultat, "destinations")[0]["identite"]
    assert "prive" not in json.dumps(resultat)


def test_alias_partages_et_repli_stable(api):
    alias = {**PARTAGE, "storage": "second"}
    copie = {**FICHIER, "volid": FICHIER["volid"].replace("local:", "second:")}
    resultat = lire(api, [FICHIER], [copie], stockages=[alias, PARTAGE])
    assert api.call_count == 4 and len(ressources(resultat)) == 2
    assert all("/pve1/" in p for p in chemins(api)[2:])
    ids = [r["identite"] for r in ressources(resultat)]
    api.reset_mock()
    reprise = lire(api, ErreurProxmox("connexion"), [FICHIER], [copie], stockages=[PARTAGE, alias])
    assert api.call_count == 5 and "/pve2/" in chemins(api)[3]
    assert [r["identite"] for r in ressources(reprise)] == ids
    assert "connexion" in codes(reprise)


@pytest.mark.parametrize("erreur", ["authentification", "permissions", "tls", "redirection", "json_invalide",
                                    "structure_invalide", "limite_collecte", "http"])
def test_sans_repli(api, erreur):
    resultat = lire(api, ErreurProxmox(erreur), stockages=[PARTAGE])
    assert api.call_count == 3 and erreur in codes(resultat)
    assert ressources(resultat) is None and ressources(resultat, "destinations")


def test_repli_unique(api):
    resultat = lire(api, ErreurProxmox("delai_depasse"), ErreurProxmox("connexion"),
                    stockages=[PARTAGE], noeuds=NOEUDS + [{"node": "pve3", "status": "online"}])
    assert api.call_count == 4 and consultations(resultat)["pve3"] == "repli_epuise"


@pytest.mark.parametrize("configuration", [
    {"disable": 1}, {"disable": "0"}, {"nodes": "absent"}, {"nodes": "pve1/.."},
    {"type": None}, {"content": None}, {"nodes": "pve1,,pve2"},
])
def test_ne_pas_elargir(api, configuration):
    resultat = lire(api, stockages=[{**LOCAL, **configuration}])
    assert api.call_count == 2 and ressources(resultat) is None
    assert "contenu_non_interroge" in codes(resultat)


def test_hors_ligne_et_restrictions(api):
    resultat = lire(api, [FICHIER], stockages=[{**LOCAL, "nodes": "pve2,pve3"}],
                    noeuds=NOEUDS + [{"node": "pve3", "status": "offline"}])
    assert api.call_count == 3 and "/pve2/" in chemins(api)[2]
    assert consultations(resultat) == {"pve2": "consulte", "pve3": "noeud_hors_ligne"}
    assert len(ressources(resultat)) == 1 and resultat["statut"] == "partielle"


def test_vide_visible_uniquement(api):
    resultat = lire(api, [], stockages=[PARTAGE])
    assert ressources(resultat) == [] and "aucune_archive_visible" in codes(resultat)
    assert resultat["perimetre"]["visibilite"] == "visible_par_compte"
    assert api.call_count == 3


def test_pbs_indirect_et_confidentialite(api):
    depot = {**PARTAGE, "type": "pbs", "storage": "depot", "namespace": "prive", "server": "prive"}
    resultat = lire(api, [{**PBS, "notes": "prive", "path": "/prive", "used": 999}], stockages=[depot])
    assert chemins(api)[2:] == ["/api2/json/nodes/pve1/storage/depot/content?content=backup"]
    champs = ressources(resultat)[0]["attributs"]
    assert champs["taille_rapportee_octets"]["etat"] == "inconnu"
    assert "taille_pbs_ambigue" in codes(resultat)
    assert champs["chiffree"]["valeur"] is champs["protegee"]["valeur"] is True
    assert champs["verification_pbs"]["valeur"] == "ok" and champs["type_invite"]["valeur"] == "lxc"
    assert all(v not in json.dumps(resultat) for v in ("prive", PBS["volid"], PBS["encrypted"]))


def test_tailles_et_champs_invalides(api):
    ligne = {"volid": "local:backup/a.tar", "format": "tar", "approximate-size": 0,
             "protected": "non", "ctime": True, "vmid": 99}
    resultat = lire(api, [ligne], [{**FICHIER, "approximate-size": 42}])
    assert "champ_invalide" in codes(resultat)
    assert "tailles_contradictoires" not in codes(resultat)
    a, b = sorted(ressources(resultat), key=lambda r: r["attributs"]["noeud_observation"]["valeur"])
    assert a["attributs"]["taille_approximative_octets"]["valeur"] == "0"
    assert a["attributs"]["creation_unix"]["etat"] == "inconnu"
    assert b["attributs"]["taille_rapportee_octets"]["valeur"] == str(2**60 + 1)
    assert b["attributs"]["taille_approximative_octets"]["valeur"] == "42"
    assert b["attributs"]["vmid"]["valeur"] == 100


@pytest.mark.parametrize("taille,estimation,attendu", [
    (12, 14, ("12", "14")), (False, 14, (None, "14")), (12, -1, ("12", None)),
])
def test_tailles_independantes(api, taille, estimation, attendu):
    resultat = lire(api, [{**FICHIER, "size": taille, "approximate-size": estimation}], stockages=[PARTAGE])
    champs = ressources(resultat)[0]["attributs"]
    assert (champs["taille_rapportee_octets"]["valeur"], champs["taille_approximative_octets"]["valeur"]) == attendu
    assert resultat["statut"] == ("partielle" if None in attendu else "complete")


def test_pbs_estimation_conservee(api):
    depot = {**PARTAGE, "type": "pbs", "storage": "depot"}
    resultat = lire(api, [{**PBS, "approximate-size": 42}], stockages=[depot])
    champs = ressources(resultat)[0]["attributs"]
    assert champs["taille_rapportee_octets"]["etat"] == "inconnu"
    assert champs["taille_approximative_octets"]["valeur"] == "42"
    assert "taille_pbs_ambigue" in codes(resultat)


@pytest.mark.parametrize("copie", [FICHIER, {"volid": FICHIER["volid"], "format": "vma.zst"}])
def test_doublons_compatibles(api, copie):
    resultat = lire(api, [copie, FICHIER], stockages=[PARTAGE])
    assert len(ressources(resultat)) == 1
    assert ressources(resultat)[0]["attributs"]["vmid"]["valeur"] == 100
    assert "identifiant_duplique" in codes(resultat)
    assert "identite_contradictoire" not in codes(resultat)


def test_doublons_et_volid(api):
    ligne = {**FICHIER, "volid": "local:backup/ok.tar"}
    mauvais = [None, {}, {"volid": "autre:backup/a"}, {"volid": "local:backup/../a"},
               {"volid": "local:backup/" + "a" * 1012}, {**FICHIER, "content": "images"}]
    resultat = lire(api, [*mauvais, ligne, ligne, FICHIER, {**FICHIER, "vmid": 101}], [])
    assert len(ressources(resultat)) == 1
    assert resultat["sections"]["sauvegardes"]["nombre_rejets"] == len(mauvais) + 3
    assert {"identifiant_duplique", "identite_contradictoire"} <= codes(resultat)


def test_decouverte_partielle(api):
    resultat = lire(api, [FICHIER], stockages=[LOCAL, {}, {"storage": "../api"}],
                    noeuds=NOEUDS + [NOEUDS[0], {}])
    assert api.call_count == 3 and "/pve1/" in chemins(api)[2]
    assert len(ressources(resultat)) == 1 and "decouverte_incomplete" in codes(resultat)


@pytest.mark.parametrize("reponses", [
    [ErreurProxmox("tls")], [[LOCAL], ErreurProxmox("permissions")], [[LOCAL], NOEUDS * 129],
    [[LOCAL] * 1025], [[LOCAL, LOCAL]], [None], [[LOCAL], []],
])
def test_decouverte_impossible(api, reponses):
    api.side_effect = reponses
    resultat = inventaire_sauvegardes_proxmox(True)
    assert ressources(resultat) is None and api.call_count <= 2


def test_budget_requetes_echecs_inclus(api):
    stockages = [{**PARTAGE, "storage": f"d{i:02}"} for i in range(20)]
    resultat = lire(api, *[ErreurProxmox("connexion") for _ in range(32)], stockages=stockages)
    assert api.call_count == 34 and "limite_collecte" in codes(resultat)
    assert len(ressources(resultat, "destinations")) == 20


def test_budget_lignes_sans_sentinelle(api, monkeypatch):
    monkeypatch.setattr(collecte_archives, "_PAR_DESTINATION", 2)
    monkeypatch.setattr(collecte_archives, "_MAX_ARCHIVES", 3)
    autre = {**FICHIER, "volid": "local:backup/autre.tar"}
    identifier = Mock(wraps=archives._identifiant)
    monkeypatch.setattr(archives, "_identifiant", identifier)
    resultat = lire(api, [FICHIER, autre, FICHIER], [FICHIER, {**FICHIER, "vmid": 101}],
                    noeuds=NOEUDS + [{"node": "pve3", "status": "online"}])
    assert api.call_count == 4 and len(ressources(resultat)) == 3
    assert identifier.call_count == 3
    assert "limite_collecte" in codes(resultat)
    assert not {"identifiant_duplique", "identite_contradictoire"} & codes(resultat)
    assert resultat["sections"]["sauvegardes"]["nombre_rejets"] == 0
    assert resultat["sections"]["sauvegardes"]["couverture"] == "limitee"
    assert consultations(resultat)["pve1"] == "consultation_partielle"


def test_budget_temps_preserve_observations(api, monkeypatch):
    monkeypatch.setattr(proxmox_http, "monotonic", lambda: 60 if api.call_count >= 3 else 0)
    resultat = lire(api, [FICHIER])
    assert api.call_count == 3 and len(ressources(resultat)) == 1
    assert consultations(resultat)["pve2"] == "limite_collecte"


def test_contrat_limite_proxmox():
    with pytest.raises(ValueError):
        replace(assemblage_archives._PROFIL, source="linux")


def test_budget_decouverte_et_interruption(api, monkeypatch):
    monkeypatch.setattr(proxmox_http, "monotonic", lambda: 10)

    def decouvrir(chemin, *, methode, budget):
        assert chemin == "/api2/json/storage"
        assert budget.par_reponse == 8 * 1024**2 and budget.restant == 32 * 1024**2 and budget.fin == 70
        budget.restant = 0
        return [LOCAL]

    api.side_effect = decouvrir
    resultat = inventaire_sauvegardes_proxmox(True)
    assert api.call_count == 1 and ressources(resultat, "destinations")
    assert ressources(resultat) is None and "limite_collecte" in codes(resultat)


def test_partage_incertain_ne_fusionne_pas(api):
    resultat = lire(api, [FICHIER], [FICHIER], stockages=[{**LOCAL, "shared": "inconnu"}])
    assert len(ressources(resultat)) == 2 and "partage_indetermine" in codes(resultat)


def test_erreur_entre_destinations(api):
    resultat = lire(api, [FICHIER], ErreurProxmox("permissions"), [],
                    noeuds=NOEUDS + [{"node": "pve3", "status": "online"}])
    assert len(ressources(resultat)) == 1 and api.call_count == 5
    assert consultations(resultat)["pve2"] == "permissions"
    assert resultat["sections"]["sauvegardes"]["couverture"] == "limitee"


def test_reponse_malformee_et_archive_partielle(api):
    resultat = lire(api, {"data": []}, [{"volid": "local:backup/" + "a" * 1011, "size": 1}])
    assert {"structure_invalide", "format_absent"} <= codes(resultat)
    assert ressources(resultat)[0]["attributs"]["taille_rapportee_octets"]["valeur"] == "1"


def test_echeance_apres_derniere_observation(api, monkeypatch):
    monkeypatch.setattr(proxmox_http, "monotonic", lambda: 60 if api.call_count == 3 else 0)
    resultat = lire(api, [FICHIER], stockages=[PARTAGE])
    assert len(ressources(resultat)) == 1 and "limite_collecte" in codes(resultat)
    assert resultat["sections"]["sauvegardes"]["couverture"] == "limitee"


def test_destinations_dupliquees_conserve_autres_stockages(api):
    autre = {**LOCAL, "storage": "autre"}
    resultat = lire(api, [FICHIER], stockages=[autre, PARTAGE, autre])
    assert api.call_count == 3 and "identifiant_duplique" in codes(resultat)
    assert len(ressources(resultat)) == len(ressources(resultat, "destinations")) == 1
