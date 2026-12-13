"""Inventaire ponctuel, sans accès à un équipement."""

from datetime import datetime, timezone
from unittest.mock import Mock

import pytest

from labpilot.proxmox import proxmox_http
from labpilot.stockage.proxmox import invites_sauvegardes as module
from labpilot.stockage.proxmox import collecte, inventaire_invites_sauvegardes_proxmox as lire


@pytest.fixture(autouse=True)
def api(monkeypatch):
    monkeypatch.setattr(module, "_maintenant", lambda: datetime(2026, 1, 1, tzinfo=timezone.utc))
    client = Mock(spec_set=["lire_donnees"])
    monkeypatch.setattr(collecte, "_transport", lambda: client)
    return client.lire_donnees


def ligne(vmid=100, **champs):
    return {"vmid": vmid, "type": "qemu", "node": "pve1", "status": "running",
            "template": 0, "pool": "lab/test", **champs}


def codes(resultat):
    return {d["code"] for d in resultat["diagnostics"]}


def test_route_budget_et_visibilite(api, monkeypatch):
    monkeypatch.setattr(proxmox_http, "monotonic", lambda: 5)
    api.return_value = []
    r = lire()
    api.assert_called_once()
    assert api.call_args.args == ("/api2/json/cluster/resources?type=vm",)
    budget = api.call_args.kwargs["budget"]
    assert api.call_args.kwargs == {"budget": budget, "methode": "GET"}
    assert budget.par_reponse == budget.restant == 8 * 1024**2
    assert budget.fin == 15
    assert r["provenance"]["route"] == api.call_args.args[0]
    assert r["visibilite"] == "visible_par_compte"
    assert r["statut"] == r["couverture"] == "complete"
    assert r["machines"] == r["templates"] == r["indetermines"] == []
    lire()
    assert api.call_args.kwargs["budget"] is not budget


@pytest.mark.parametrize("type_invite", ["qemu", "lxc"])
@pytest.mark.parametrize("etat", ["running", "stopped"])
@pytest.mark.parametrize("modele", [False, 0, True, 1])
def test_projection(api, type_invite, etat, modele):
    api.return_value = [ligne(type=type_invite, status=etat, template=modele, name="ignore", tags="ignore")]
    r = lire()
    assert r["statut"] == "complete"
    assert r["observations_examinees"] == 1 and r["observations_rejetees"] == 0
    assert r["templates" if modele else "machines"] == [{
        "vmid": 100, "type": type_invite, "noeud": {"etat": "connu", "valeur": "pve1"},
        "etat": {"etat": "connu", "valeur": etat}, "pool": {"etat": "connu", "valeur": "lab/test"},
        "template": {"etat": "connu", "valeur": bool(modele)},
    }]
    assert r["machines" if modele else "templates"] == r["indetermines"] == []
    assert "ignore" not in repr(r)


@pytest.mark.parametrize("valeur", [None, "0", 2, 1.0, []])
def test_indetermines(api, valeur):
    a = ligne()
    del a["template"]
    del a["pool"]
    api.return_value = [a, ligne(101, template=valeur, pool="../prive", status="unknown", node=[])]
    r = lire()
    assert r["statut"] == "partielle" and r["observations_rejetees"] == 0
    assert r["machines"] == r["templates"] == []
    premier, second = r["indetermines"]
    assert premier["template"] == premier["pool"] == {"etat": "absent", "valeur": None}
    assert second["template"] == second["pool"] == second["noeud"] == {"etat": "invalide", "valeur": None}
    assert second["etat"] == {"etat": "non_demontre", "valeur": None}
    assert "prive" not in repr(r)


def test_pool_masque_et_etats(api):
    a = ligne()
    del a["pool"]
    api.return_value = [a]
    r = lire()
    assert codes(r) == {"pool_absent"} and r["statut"] == "complete"
    del a["status"]
    api.return_value.append(ligne(101, status=False))
    r = lire()
    assert codes(r) == {"pool_absent", "etat_absent", "etat_invalide"}
    assert len(r["machines"]) == 2 and r["statut"] == "partielle"


@pytest.mark.parametrize("vmid", [None, True, 99, 10**9, "101", 101.0, [], {}])
def test_rejets_independants(api, vmid):
    api.return_value = [ligne(), ligne(vmid), ligne(102, type="node"), {}, None, {"vmid": 103}]
    r = lire()
    assert [i["vmid"] for i in r["machines"]] == [100]
    assert r["observations_rejetees"] == 5 and r["couverture"] == "limitee"
    assert codes(r) == {"vmid_invalide", "type_invalide", "vmid_absent", "ligne_invalide", "type_absent"}


@pytest.mark.parametrize("autre", [ligne("+0100"), ligne(100.0), ligne(type=None)])
def test_alias(api, autre):
    api.return_value = [ligne(), autre]
    r = lire()
    assert "identite_ambigue" in codes(r)
    assert r["observations_rejetees"] == 2
    assert r["machines"] is None and r["statut"] == "indisponible"


@pytest.mark.parametrize("alias", ["  +000999999999 ", "0" * 5000 + "999999999", 999999999.0])
def test_alias_borne_haute_isole_la_collision(api, alias):
    api.return_value = [ligne(alias), ligne(), ligne(999999999)]
    r = lire()
    assert [i["vmid"] for i in r["machines"]] == [100]
    assert r["observations_rejetees"] == 2
    assert codes(r) == {"vmid_invalide", "identite_ambigue"}


@pytest.mark.parametrize("valeur", ["100.0", "1e2", "++100", "１００", "1" * 5000, 100.5, True])
def test_vmid_invalide_sans_collision(api, valeur):
    api.return_value = [ligne(), ligne(valeur)]
    r = lire()
    assert [i["vmid"] for i in r["machines"]] == [100]
    assert r["observations_rejetees"] == 1
    assert codes(r) == {"vmid_invalide"}


@pytest.mark.parametrize("champ", [dict(type="lxc"), dict(node="pve2"), dict(template=True),
                                   dict(pool="autre"), dict(status="stopped")])
def test_doublons_et_ordre(api, champ):
    api.return_value = [ligne(104), ligne(101, name="a"), ligne(), ligne(101, name="b", template=False),
                        ligne(**champ), ligne(102), ligne()]
    r = lire()
    api.return_value.reverse()
    assert lire() == r
    assert [i["vmid"] for i in r["machines"]] == [101, 102, 104]
    assert r["observations_rejetees"] == 4
    assert r["diagnostics"] == [
        {"code": "doublon_identique", "nombre": 1, "vmid": 101},
        {"code": "observations_contradictoires", "nombre": 3, "vmid": 100},
    ]


@pytest.mark.parametrize("valeur", [None, {}, "invalide"])
def test_structure(api, valeur):
    api.return_value = valeur
    r = lire()
    assert codes(r) == {"structure_invalide"}
    assert r["couverture"] == "inconnue" and r["machines"] is None


def test_plafond_sans_sentinelle(api):
    api.return_value = [ligne(i) for i in range(100, 10100)]
    assert not lire()["tronque"]
    api.return_value.append(ligne(template=True))
    r = lire()
    assert r["tronque"] and r["statut"] == "partielle"
    assert r["observations_examinees"] == len(r["machines"]) == 10000
    assert r["observations_rejetees"] == 0 and codes(r) == {"limite_collecte"}


def test_corps_trop_grand(api):
    reponse = Mock(headers={"Content-Length": str(8 * 1024**2 + 1)})
    api.side_effect = lambda route, methode, budget: budget.lire(reponse)
    r = lire()
    reponse.read1.assert_not_called()
    assert codes(r) == {"limite_collecte"} and r["machines"] is None


@pytest.mark.parametrize("code", ["tls", "http", "authentification", "permissions", "delai_depasse",
                                  "connexion", "redirection", "json_invalide"])
def test_erreur_sans_relance(api, code):
    api.side_effect = proxmox_http.ErreurProxmox(code)
    r = lire()
    api.assert_called_once()
    assert codes(r) == {code} and r["observations_examinees"] == 0
    assert r["statut"] == "indisponible" and r["couverture"] == "inconnue"
    assert r["machines"] is r["templates"] is r["indetermines"] is None


@pytest.mark.parametrize("erreur", [False, True])
@pytest.mark.parametrize("recul", [False, True])
def test_intervalle_utc(api, monkeypatch, erreur, recul):
    debut = datetime(2026, 1, 1, 12, 0, 0, 123456, tzinfo=timezone.utc)
    fin = debut.replace(hour=11 if recul else 13, microsecond=7)
    instants = iter([debut, fin])
    ordre = []
    normaliser = module._normaliser

    def horloge():
        ordre.append("heure")
        return next(instants)

    def transport():
        ordre.append("transport")
        if erreur:
            raise proxmox_http.ErreurProxmox("tls")
        return Mock(lire_donnees=api)

    def observer(lignes):
        resultat = normaliser(lignes)
        ordre.append("normalisation")
        return resultat

    monkeypatch.setattr(module, "_maintenant", horloge)
    monkeypatch.setattr(collecte, "_transport", transport)
    monkeypatch.setattr(module, "_normaliser", observer)
    api.return_value = [ligne()]
    r = lire()
    assert ordre == ["heure", "transport"] + ([] if erreur else ["normalisation"]) + ["heure"]
    assert r["provenance"]["debut_collecte_utc"] == "2026-01-01T12:00:00.123456Z"
    assert r["provenance"]["fin_collecte_utc"] == f"2026-01-01T{fin.hour}:00:00.000007Z"
    assert codes(r) == ({"tls"} if erreur else set()) | ({"recul_horloge"} if recul else set())
    if erreur:
        assert (r["statut"], r["couverture"]) == ("indisponible", "inconnue")
    else:
        assert r["machines"][0]["vmid"] == 100
        assert (r["statut"], r["couverture"]) == (("partielle", "limitee") if recul else ("complete", "complete"))


@pytest.mark.parametrize("alterer", [
    lambda r: r.update(brut={}),
    lambda r: r.pop("statut"),
    lambda r: r.update(visibilite="cluster"),
    lambda r: r.update(tronque=0),
    lambda r: r.update(tronque=True),
    lambda r: r.update(observations_rejetees=False),
    lambda r: r.update(observations_examinees=4),
    lambda r: r.update(observations_examinees=3, observations_rejetees=1),
    lambda r: r.update(statut="indisponible"),
    lambda r: r.update(couverture="limitee"),
    lambda r: r.update(indetermines=None),
    lambda r: r["templates"][0].update(vmid=100),
    lambda r: r["templates"][0]["template"].update(valeur=False),
    lambda r: r["machines"][0]["template"].update(valeur=0),
    lambda r: r["machines"][0].update(name="brut"),
    lambda r: r["machines"][0].update(type="node"),
    lambda r: r["machines"][0]["pool"].update(valeur="../test"),
    lambda r: r["machines"][0]["etat"].update(etat="absent"),
    lambda r: r["machines"][0]["noeud"].update(brut="test"),
    lambda r: r["provenance"].update(route="/autre"),
    lambda r: r["provenance"].update(brut="test"),
    lambda r: r["provenance"].update(debut_collecte_utc="2026-02-30T00:00:00.000000Z"),
    lambda r: r["provenance"].update(fin_collecte_utc="2026-01-01T00:00:00Z"),
    lambda r: r["provenance"].update(fin_collecte_utc="2026-01-01T00:00:00.000000+00:00"),
    lambda r: r["provenance"].update(fin_collecte_utc="2025-12-31T23:59:59.999999Z"),
    lambda r: r["diagnostics"].append(dict(code="recul_horloge", nombre=1)),
    lambda r: r["diagnostics"].append(dict(code="inconnu", nombre=1)),
    lambda r: r["diagnostics"].append(dict(code="pool_absent", nombre=1, vmid=100)),
])
def test_rejet_contrat_incoherent(api, alterer):
    api.return_value = [ligne(), ligne(101, template=True)]
    r = lire()
    alterer(r)
    with pytest.raises(RuntimeError, match="Contrat interne"):
        module._valider_resultat(r)


@pytest.mark.parametrize("alterer", [
    lambda d: d.clear(),
    lambda d: d.reverse(),
    lambda d: d.append(d[-1]),
    lambda d: d[0].update(nombre=True),
    lambda d: d[0].update(vmid=101),
    lambda d: d[1].update(brut="test"),
])
def test_rejet_diagnostics_incoherents(api, alterer):
    api.return_value = [ligne(pool=None), ligne(pool=None)]
    r = lire()
    alterer(r["diagnostics"])
    with pytest.raises(RuntimeError, match="Contrat interne"):
        module._valider_resultat(r)


def test_controle_final_sur_chemin_public(api, monkeypatch):
    api.return_value = []
    monkeypatch.setattr(module, "_normaliser", lambda lignes: {"provenance": {}, "brut": "test"})
    with pytest.raises(RuntimeError, match="Contrat interne"):
        lire()
