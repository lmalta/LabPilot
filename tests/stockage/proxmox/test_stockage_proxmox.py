"""Contrats publics, réponses synthétiques et interdiction du transport réel."""

import json
from dataclasses import replace
from unittest.mock import Mock, call

import pytest

from labpilot.proxmox.proxmox_http import ErreurProxmox
from labpilot.stockage.proxmox import (
    assemblage, collecte, etat_stockage_noeud_proxmox, inventaire_stockage_proxmox,
)
from labpilot.stockage.stockage_contrats import CAPACITE_MAX, construire_resultat_stockage


_NOEUDS = [{"node": "pve1", "status": "online"}, {"node": "pve2", "status": "online"}]
_LOCAL = {"storage": "local", "type": "dir", "shared": 0, "enabled": 1, "active": 1,
          "total": 100, "used": 35, "avail": 60}
_PARTAGE = {**_LOCAL, "storage": "commun", "type": "nfs", "shared": 1}


@pytest.fixture(autouse=True)
def api(monkeypatch):
    def interdit(*args, **kwargs):
        pytest.fail("Transport Proxmox réel interdit.")

    monkeypatch.setattr(collecte, "TransportProxmox", interdit)
    client = Mock(spec_set=["lire_donnees"])
    monkeypatch.setattr(collecte, "_transport", lambda: client)
    return client.lire_donnees


def ressources(resultat):
    return resultat["sections"]["stockages"]["ressources"]


def codes(resultat):
    return {d["code"] for d in resultat["diagnostics"]}


def etat(api, lignes):
    api.side_effect = [_NOEUDS, lignes]
    return etat_stockage_noeud_proxmox("pve1")


def test_declaration_seule_et_liste_blanche(api):
    api.return_value = [
        {"storage": "local", "type": "dir", "content": "iso,images", "total": 123},
        {"storage": "commun", "type": "plugin-inconnu", "shared": True, "disable": 1,
         "content": "none", "nodes": "pve2,pve1", "password": "prive-fictif", "path": "/prive-fictif"},
    ]
    resultat = inventaire_stockage_proxmox()
    api.assert_called_once_with("/api2/json/storage", methode="GET")
    assert resultat["statut"] == "complete" and "prive-fictif" not in json.dumps(resultat)
    assert resultat["perimetre"]["visibilite"] == "visible_par_compte"
    commun, local = ressources(resultat)
    assert commun["identite"]["identifiant_natif"] == "commun"
    assert commun["etat_administratif"]["valeur"] == "desactive"
    assert commun["capacites"] == {} and commun["disponibilite"]["etat"] == "non_demande"
    assert {k: v["valeur"] for k, v in commun["attributs"].items()} == {
        "type_stockage": "plugin-inconnu", "partage": True,
        "noeuds_autorises": ["pve1", "pve2"], "contenus_autorises": [],
    }
    assert local["attributs"]["partage"]["valeur"] is False
    assert local["attributs"]["noeuds_autorises"]["valeur"] == []
    assert local["attributs"]["contenus_autorises"]["valeur"] == ["images", "iso"]
    assert local["etat_administratif"]["valeur"] == "active"


def test_identites_distinctes_meme_si_le_noeud_se_nomme_cluster(api):
    api.side_effect = [[{**_LOCAL, "content": "iso"}], [{"node": "cluster", "status": "online"}], [_LOCAL]]
    declaration, = ressources(inventaire_stockage_proxmox())
    observation, = ressources(etat_stockage_noeud_proxmox("cluster"))
    assert declaration["identite"] != observation["identite"]
    assert observation["identite"]["equipement"] == "cluster"


def test_vues_par_noeud_sans_somme(api):
    api.side_effect = [_NOEUDS, [_LOCAL, _PARTAGE], _NOEUDS, [_PARTAGE]]
    for nom, nombre in (("pve1", 2), ("pve2", 1)):
        resultat = etat_stockage_noeud_proxmox(nom)
        assert resultat["statut"] == "complete"
        assert set(resultat) == {"statut", "sections", "diagnostics", "perimetre"}
        assert set(resultat["sections"]) == {"stockages"} and len(ressources(resultat)) == nombre
        commun = ressources(resultat)[0]
        assert commun["identite"]["equipement"] == nom
        assert commun["attributs"]["partage"]["valeur"] is True
        assert commun["disponibilite"]["valeur"] == "accessible"
        assert commun["etat_administratif"]["valeur"] == "active"
        assert {k: v["valeur"] for k, v in commun["capacites"].items()} == {
            "capacite_totale_octets": "100", "capacite_utilisee_octets": "35",
            "capacite_disponible_octets": "60",
        }
        for info in commun["capacites"].values():
            assert info["provenance"]["perimetre_mesure"]["ressource"] == commun["identite"]
    assert api.call_args_list == [
        call("/api2/json/nodes", methode="GET"), call("/api2/json/nodes/pve1/storage", methode="GET"),
        call("/api2/json/nodes", methode="GET"), call("/api2/json/nodes/pve2/storage", methode="GET"),
    ]


@pytest.mark.parametrize("nom", [True, None, 1, "", "pve/1", "pve?a", "..", "pve%20", "a\n", "a"*254])
def test_parametre_avant_transport(api, nom, monkeypatch):
    monkeypatch.setattr(collecte, "_transport", lambda: pytest.fail("Transport prématuré"))
    with pytest.raises(ValueError, match="Nom de nœud"):
        etat_stockage_noeud_proxmox(nom)
    api.assert_not_called()


@pytest.mark.parametrize("liste,code", [
    ([], "noeud_non_visible"), ([{"node": "pve1", "status": "offline"}], "noeud_hors_ligne"),
    ([{"node": "pve1", "status": "unknown"}], "etat_noeud_inconnu"),
    ({"node": "pve1"}, "structure_invalide"), (_NOEUDS * 2, "structure_invalide"),
    ([{"node": "pve1"}], "structure_invalide"), ([None], "structure_invalide"),
    (_NOEUDS * 129, "limite_collecte"),
])
def test_refus_avant_etat(api, liste, code):
    api.return_value = liste
    resultat = etat_stockage_noeud_proxmox("pve1")
    assert resultat["statut"] == "indisponible" and code in codes(resultat)
    api.assert_called_once_with("/api2/json/nodes", methode="GET")


@pytest.mark.parametrize("code", ["permissions", "authentification", "tls", "delai_depasse", "json_invalide"])
def test_erreurs_transport(api, code):
    api.side_effect = [ErreurProxmox(code), _NOEUDS, ErreurProxmox(code)]
    for resultat in (inventaire_stockage_proxmox(), etat_stockage_noeud_proxmox("pve2")):
        assert resultat["statut"] == "indisponible" and ressources(resultat) is None
        assert codes(resultat) == {code, "couverture_non_etablie"}


@pytest.mark.parametrize("lignes,code", [
    (None, "structure_invalide"), ({"data": []}, "structure_invalide"),
    ([_LOCAL] * 1025, "limite_collecte"), ([None, {}, {"storage": "../prive"}], "lignes_rejetees"),
    ([_PARTAGE, _PARTAGE], "identifiant_duplique"),
])
def test_reponse_inexploitable(api, lignes, code):
    resultat = etat(api, lignes)
    assert resultat["statut"] == "indisponible" and code in codes(resultat)
    assert ressources(resultat) is None


def test_rejets_doublons_et_liste_vide(api):
    resultat = etat(api, [_LOCAL, _PARTAGE, {**_PARTAGE, "used": 0}, None])
    assert resultat["statut"] == "partielle" and ressources(resultat)[0]["identite"]["identifiant_natif"] == "local"
    assert len(ressources(resultat)) == 1
    assert resultat["sections"]["stockages"]["nombre_rejets"] == 3
    assert codes(resultat) == {"lignes_rejetees", "couverture_limitee", "identifiant_duplique"}
    vide = etat(api, [])
    assert vide["statut"] == "complete" and ressources(vide) == []


@pytest.mark.parametrize("enabled,etat_attendu", [(0, "non_applicable"), (1, "indisponible")])
def test_zero_de_substitution(api, enabled, etat_attendu):
    resultat = etat(api, [{**_LOCAL, "enabled": enabled, "active": 0, "used": 0, "avail": 0, "total": 0}])
    stockage, = ressources(resultat)
    assert all(v == {"etat": etat_attendu, "valeur": None} for v in stockage["capacites"].values())
    if enabled:
        assert stockage["disponibilite"]["valeur"] == "inaccessible" and resultat["statut"] == "partielle"
    else:
        assert stockage["disponibilite"]["etat"] == "non_applicable" and resultat["statut"] == "complete"


def test_zero_mesure_et_precision(api):
    resultat = etat(api, [{**_LOCAL, "used": 0, "total": 2**60, "avail": 2**60}])
    mesures = ressources(resultat)[0]["capacites"]
    assert mesures["capacite_utilisee_octets"]["valeur"] == "0"
    assert mesures["capacite_totale_octets"]["valeur"] == str(2**60)
    assert resultat["statut"] == "complete"


@pytest.mark.parametrize("valeur,code", [
    (None, "champ_nul"), (False, "champ_invalide"), ("0", "champ_invalide"),
    (-1, "champ_invalide"), (1.5, "champ_invalide"), (CAPACITE_MAX + 1, "champ_invalide"),
    (41, "capacites_incoherentes"),
])
def test_capacites_invalides(api, valeur, code):
    resultat = etat(api, [{**_LOCAL, "used": valeur}])
    assert resultat["statut"] == "partielle" and code in codes(resultat)
    mesures = ressources(resultat)[0]["capacites"]
    assert mesures["capacite_utilisee_octets"]["valeur"] is None
    assert mesures["capacite_totale_octets"]["valeur"] == (None if valeur == 41 else "100")


@pytest.mark.parametrize("plugin", ["dir", "lvm", "lvmthin", "zfs", "zfspool", "rbd"])
@pytest.mark.parametrize("used,avail,attendu", [
    (101, 10, (None, None, "10")),
    (10, 101, (None, "10", None)),
    (101, 101, (None, None, None)),
    (60, 41, (None, None, None)),
])
def test_conserver_les_mesures_hors_conflit(api, plugin, used, avail, attendu):
    resultat = etat(api, [{**_LOCAL, "type": plugin, "used": used, "avail": avail}])
    assert resultat["statut"] == "partielle"
    assert codes(resultat) == {"capacites_incoherentes", "couverture_limitee"}
    mesures = ressources(resultat)[0]["capacites"]
    for nom, valeur in zip(("totale", "utilisee", "disponible"), attendu):
        info = mesures[f"capacite_{nom}_octets"]
        if valeur is None:
            assert info == {"etat": "inconnu", "valeur": None}
        else:
            assert info["etat"] == "connu" and info["valeur"] == valeur
            assert info["provenance"]["methode"] == "etat_stockage_noeud"


def test_plugin_inconnu_sans_hypothese_de_somme(api):
    resultat = etat(api, [{**_LOCAL, "type": "extension", "used": 70, "avail": 60}])
    assert resultat["statut"] == "complete" and not codes(resultat)
    mesures = ressources(resultat)[0]["capacites"]
    assert mesures["capacite_utilisee_octets"]["valeur"] == "70"
    assert mesures["capacite_disponible_octets"]["valeur"] == "60"
    assert mesures["capacite_totale_octets"]["valeur"] == "100"


@pytest.mark.parametrize("options,administratif,disponibilite,capacites,cause", [
    ({"enabled": False, "active": True}, "desactive", "non_applicable", "non_applicable", "activation_incoherente"),
    ({"active": True}, None, "accessible", "connu", "champ_absent"),
    ({"enabled": 2, "active": False}, None, "inaccessible", "indisponible", "champ_invalide"),
    ({"enabled": True}, "active", "inconnu", "inconnu", "champ_absent"),
    ({"enabled": True, "active": None}, "active", "inconnu", "inconnu", "champ_nul"),
    ({"enabled": True, "active": "0"}, "active", "inconnu", "inconnu", "champ_invalide"),
])
def test_projection_activation_et_disponibilite(api, options, administratif, disponibilite, capacites, cause):
    ligne = {k: v for k, v in _LOCAL.items() if k not in ("enabled", "active")}
    resultat = etat(api, [{**ligne, **options}])
    stockage, = ressources(resultat)
    assert "faits" not in stockage
    assert resultat["statut"] == "partielle"
    assert resultat["sections"]["stockages"]["couverture"] == "limitee"
    assert stockage["etat_administratif"]["valeur"] == administratif
    assert stockage["etat_administratif"]["etat"] == ("connu" if administratif else "inconnu")
    if disponibilite in ("accessible", "inaccessible"):
        assert stockage["disponibilite"]["etat"] == "connu"
        assert stockage["disponibilite"]["valeur"] == disponibilite
    else:
        assert stockage["disponibilite"] == {"etat": disponibilite, "valeur": None}
    mesures = stockage["capacites"]
    assert len(mesures) == 3
    if capacites == "connu":
        assert {info["valeur"] for info in mesures.values()} == {"100", "35", "60"}
    else:
        assert all(info == {"etat": capacites, "valeur": None} for info in mesures.values())
    attendus = {cause, "couverture_limitee"}
    if capacites == "indisponible":
        attendus.add("information_indisponible")
        assert {d["champ"] for d in resultat["diagnostics"] if "champ" in d} == set(mesures)
    assert codes(resultat) == attendus


def test_noeud_un_caractere_et_stockage_deux_minimum(api):
    api.side_effect = [[{"node": "a", "status": "online"}],
                       [{**_LOCAL, "storage": "a"}, {**_LOCAL, "storage": "ab"}]]
    resultat = etat_stockage_noeud_proxmox("a")
    stockage, = ressources(resultat)
    assert stockage["identite"]["identifiant_natif"] == "ab"
    assert resultat["sections"]["stockages"]["nombre_rejets"] == 1


def test_champs_absents_et_contradiction(api):
    resultat = etat(api, [{"storage": "vide"}, {**_LOCAL, "enabled": 0}])
    assert {"champ_absent", "activation_incoherente"} <= codes(resultat)
    assert resultat["statut"] == "partielle"
    assert ressources(resultat)[1]["etat_administratif"]["etat"] == "inconnu"


@pytest.mark.parametrize("cle,valeur", [
    ("nodes", "pve1,pve1"), ("nodes", []), ("nodes", "pve/1"), ("shared", "1"),
    ("disable", 2), ("type", "https://prive-fictif"), ("content", "none,iso"), ("content", "iso,,backup"),
])
def test_attributs_invalides_sans_echo(api, cle, valeur):
    api.return_value = [{"storage": "local", "type": "dir", "content": "iso", cle: valeur}]
    resultat = inventaire_stockage_proxmox()
    assert resultat["statut"] == "partielle" and "champ_invalide" in codes(resultat)
    assert "prive-fictif" not in json.dumps(resultat)


def test_extension_reservee_et_revalidation(api):
    profil = assemblage._DECLARATION
    with pytest.raises(ValueError, match="réservés"):
        replace(profil, source="linux_local")
    api.return_value = [{"storage": "local", "type": "dir", "content": "iso"}]
    resultat = inventaire_stockage_proxmox()
    ressources(resultat)[0]["attributs"]["partage"]["valeur"] = 1
    with pytest.raises(ValueError, match="Attribut"):
        construire_resultat_stockage(profil, resultat["perimetre"], {"stockages": frozenset()},
                                      resultat["sections"], [])
