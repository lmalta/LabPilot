"""Toutes les réponses PVE sont fictives, y compris la découverte."""

from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest

from labpilot.proxmox import proxmox_http
from labpilot.proxmox.proxmox_http import ErreurProxmox
from labpilot.stockage.proxmox import collecte_historique as module
from labpilot.stockage.proxmox import historique_sauvegardes_proxmox as lire
from labpilot.stockage.proxmox.validation_historique import valider_resultat


DEBUT = "2026-01-01T12:00:00.123456Z"
FIN = "2026-01-01T12:01:00.000000Z"


@pytest.fixture(autouse=True)
def api(monkeypatch):
    client = Mock(spec_set=["lire_donnees"])
    monkeypatch.setattr(module.collecte, "_transport", lambda: client)
    monkeypatch.setattr(module, "_maintenant", lambda: DEBUT)
    monkeypatch.setattr(proxmox_http, "monotonic", lambda: 10)
    return client.lire_donnees


def nodes(*noms):
    return [{"node": n, "status": "online"} for n in noms]


def ligne(i=1, nom="a", cible="100", debut=100, **champs):
    return {"node": nom, "type": "vzdump", "id": cible, "user": "prive", "tokenid": "interdit",
            "upid": f"UPID:{nom}:{i:08X}:000000001:{debut:08X}:vzdump:{cible}:prive@pve:",
            "pid": i, "starttime": debut, "endtime": 201, "status": "OK", **champs}


def page(nom="a", offset=0, taille=100):
    return [ligne(i, nom) for i in range(offset, offset + taille)]


def collecter(api, *lignes):
    api.side_effect = [nodes("a"), list(lignes)]
    return lire(100, 200)


@pytest.mark.parametrize("bornes", [(True, 1), (-1, 10), (1, 0), (0, 1.0), ("1", 2), (0, 2**53), (None, 1)])
def test_fenetre_avant_transport(api, monkeypatch, bornes):
    transport = Mock()
    monkeypatch.setattr(module.collecte, "_transport", transport)
    with pytest.raises(ValueError):
        lire(*bornes)
    transport.assert_not_called()


@pytest.mark.parametrize("statut,attendu", [
    ("OK", "succes"), ("WARNINGS: 2", "avertissement"), ("erreur prive", "echec"),
    ("unexpected status", "indeterminee"), ("unknown", "indeterminee"), (None, "indeterminee"),
    ("RUNNING", "indeterminee"), ([], "indeterminee"),
])
def test_projection(api, statut, attendu):
    r = collecter(api, ligne(status=statut))
    e, = r["executions"]
    assert e["resultat"] == attendu and e["vmid_candidat"] == 100
    assert e["debut_unix"] == 100 and e["fin_unix"] == 201
    assert len(e["identite"]) == 64
    assert all(x not in repr(r) for x in ("UPID", "pid", "prive", "interdit", "user", "tokenid"))
    assert (r["statut"] == "partielle") == (attendu == "indeterminee")


def test_groupe_actif_et_incoherences(api):
    actif = ligne(cible="", status="RUNNING")
    del actif["endtime"]
    r = collecter(api, actif, ligne(2, endtime=99), ligne(3, endtime=None),
                  dict(actif, status="OK", upid=ligne(4, cible="")["upid"]))
    assert all(e["fin_unix"] is None for e in r["executions"])
    assert sorted(e["resultat"] for e in r["executions"]) == ["en_cours"] + ["indeterminee"] * 3
    r = collecter(api, ligne(cible="", status="group failed"))
    assert r["executions"][0]["vmid_candidat"] is None


def test_rejets_et_bornes_inclusives(api):
    r = collecter(api, ligne(debut=99), ligne(debut=201), ligne(3, debut=200), ligne(4, type="autre"),
                  None, ligne(5, upid="brut"), ligne(6, node="b"), ligne(7, id="123"), ligne(8, starttime=True))
    assert r["compteurs"]["rejetees"] == 8
    assert r["executions"][0]["debut_unix"] == 200
    assert r["statut"] == "partielle"
    api.side_effect = [nodes("a"), [ligne()]]
    assert lire(100, 100)["statut"] == "complete"


def test_identites_et_determinisme(api):
    lignes = [ligne(), ligne(user="autre"), ligne(2), ligne(2, status="erreur"),
              ligne(3), ligne(3, starttime=101), ligne(4)]
    r = collecter(api, *lignes)
    assert r == collecter(api, *reversed(lignes))
    assert r["compteurs"]["rejetees"] == 5 and len(r["executions"]) == 2
    assert r["noeuds"]["a"]["diagnostics"] == ["doublon", "identite_ambigue", "observation_invalide"]


def test_tours_routes_et_budgets(api):
    api.side_effect = [nodes("b", "a"), page(), page("b"), [ligne(1)], []]
    r = lire(1, 200)
    appels = api.call_args_list
    assert appels[0].args == ("/api2/json/nodes",)
    decouverte = appels[0].kwargs["budget"]
    budget = appels[1].kwargs["budget"]
    assert decouverte.restant == budget.par_reponse == 8 * 1024**2
    assert budget.restant == 32 * 1024**2 and budget.fin == 70 and budget.delai() == 10
    assert decouverte.fin == 20
    assert len(appels) == 5
    for appel, nom, start in zip(appels[1:], "abab", [0, 0, 100, 100]):
        assert appel.kwargs == {"methode": "GET", "budget": budget}
        url = urlsplit(appel.args[0])
        assert url.path == f"/api2/json/nodes/{nom}/tasks"
        assert parse_qs(url.query) == {"typefilter": ["vzdump"], "source": ["all"], "start": [str(start)],
                                      "limit": ["100"], "since": ["1"], "until": ["200"]}
    assert len(r["executions"]) == 200
    assert r["noeuds"]["b"]["couverture"] == "complete"
    assert r["noeuds"]["a"]["diagnostics"] == ["doublon"]


@pytest.mark.parametrize("taille", [99, 100, 101])
def test_derniere_page(api, taille):
    api.side_effect = [nodes("a"), *(page(offset=i * 100) for i in range(4)), page(offset=400, taille=taille)]
    r = lire(0, 100)
    assert api.call_count == 6 and len(r["executions"]) == min(500, 400 + taille)
    assert r["limites"] == {99: [], 100: ["pages"], 101: ["taille_page"]}[taille]
    assert (r["statut"] == "complete") == (taille == 99)


@pytest.mark.parametrize("nombre", [32, 33, 256, 257])
def test_nombre_noeuds(api, nombre):
    api.side_effect = [nodes(*(f"n{i:03}" for i in range(nombre))), *([[]] * 32)]
    r = lire(0, 100)
    assert len(r["noeuds"]) == min(nombre, 256)
    assert api.call_count == 33 and r["compteurs"]["requetes"] == 32
    assert ("noeuds" in r["limites"]) == (nombre > 256)
    assert ("requetes" in r["limites"]) == (nombre > 32)
    assert (r["statut"] == "complete") == (nombre == 32)


def test_plafond_observations(api):
    noms = [f"n{i}" for i in range(32)]
    api.side_effect = [nodes(*noms), *(page(n) for n in sorted(noms))]
    r = lire(0, 100)
    assert len(r["executions"]) == r["compteurs"]["examinees"] == 3200
    assert r["limites"] == ["observations", "requetes"]
    assert all(n["couverture"] == "limitee" for n in r["noeuds"].values())


@pytest.mark.parametrize("code", ["permissions", "tls", "delai_depasse", "connexion", "json_invalide",
                                   "http", "redirection", "authentification", "limite_collecte"])
def test_erreur_partielle(api, code):
    api.side_effect = [nodes("a", "b"), page(), ErreurProxmox(code), []]
    r = lire(0, 100)
    assert r["statut"] == "partielle" and len(r["executions"]) == 100
    assert r["noeuds"]["b"]["diagnostics"] == [code]
    assert api.call_count == (3 if code in ("tls", "redirection", "authentification") else 4)


@pytest.mark.parametrize("reponse", [[], {}, [None], ErreurProxmox("permissions"), ErreurProxmox("tls")])
def test_decouverte_indisponible(api, reponse):
    api.side_effect = [reponse]
    r = lire(0, 100)
    assert r["executions"] is None and r["statut"] == "indisponible" and r["diagnostics"]


def test_noeuds_invalides(api):
    api.side_effect = [nodes("a", "b", "b", "../x") + [{"node": "c", "status": "offline"}], []]
    r = lire(0, 100)
    assert api.call_count == 2 and r["statut"] == "partielle"
    assert r["executions"] == [] and set(r["noeuds"]) == {"a", "b", "c"}


def test_erreur_apres_page(api):
    api.side_effect = [nodes("a"), page(), {}]
    r = lire(0, 100)
    assert len(r["executions"]) == 100 and r["noeuds"]["a"]["couverture"] == "limitee"


@pytest.mark.parametrize("limite", ["temps", "octets"])
def test_epuisement(api, monkeypatch, limite):
    def repondre(route, methode, budget):
        if route.endswith("/nodes"):
            return nodes("a", "b")
        if limite == "temps":
            monkeypatch.setattr(proxmox_http, "monotonic", lambda: 71)
        else:
            budget.restant = 0
        return [ligne()]
    api.side_effect = repondre
    r = lire(0, 100)
    assert api.call_count == 2 and r["limites"] == [limite]
    assert len(r["executions"]) == 1 and r["noeuds"]["b"]["couverture"] == "inconnue"


@pytest.mark.parametrize("erreur", [True, False])
def test_horloge(api, monkeypatch, erreur):
    instants = iter([FIN, DEBUT])
    monkeypatch.setattr(module, "_maintenant", lambda: next(instants))
    api.side_effect = [ErreurProxmox("tls")] if erreur else [nodes("a"), []]
    r = lire(0, 100)
    assert r["provenance"]["debut_collecte_utc"] == FIN and r["provenance"]["fin_collecte_utc"] == DEBUT
    assert "recul_horloge" in r["diagnostics"]
    assert r["statut"] == ("indisponible" if erreur else "partielle")


@pytest.mark.parametrize("modifier", [
    lambda r: r.update(brut="test"), lambda r: r.update(statut="partielle"),
    lambda r: r["executions"][0].update(upid="brut"), lambda r: r["executions"][0].update(identite="brut"),
    lambda r: r["executions"][0].update(resultat="en_cours"), lambda r: r["executions"][0].update(vmid_candidat=True),
    lambda r: r["executions"].append(r["executions"][0]), lambda r: r["compteurs"].update(examinees=True),
    lambda r: r["noeuds"]["a"].update(couverture="inconnue"), lambda r: r["fenetre"].update(since=101),
    lambda r: r["diagnostics"].append("brut"), lambda r: r["limites"].append("temps"),
    lambda r: r["provenance"].update(fin_collecte_utc="invalide"),
])
def test_contrat(api, modifier):
    r = collecter(api, ligne())
    modifier(r)
    with pytest.raises(RuntimeError, match="Contrat interne"):
        valider_resultat(r)


@pytest.mark.parametrize("decouverte", [True, False])
def test_corps_hors_budget_avant_lecture(api, decouverte):
    reponse = Mock(headers={"Content-Length": str(8 * 1024**2 + 1)})

    def repondre(route, methode, budget):
        if route.endswith("/nodes") and not decouverte:
            return nodes("a")
        return budget.lire(reponse)

    api.side_effect = repondre
    r = lire(0, 100)
    reponse.read1.assert_not_called()
    assert r["limites"] == ["octets_decouverte" if decouverte else "octets"]
    assert r["executions"] is None and r["couverture"] == "inconnue"


def test_octets_cumules_separes(api):
    def repondre(route, methode, budget):
        if route.endswith("/nodes"):
            budget.restant -= 123
            return nodes("a")
        budget.restant -= 8 * 1024**2
        return page(offset=api.call_count * 100)

    api.side_effect = repondre
    r = lire(0, 100)
    assert r["compteurs"]["octets_decouverte"] == 123
    assert r["compteurs"]["octets_historique"] == 32 * 1024**2
    assert r["limites"] == ["octets"] and len(r["executions"]) == 400
    assert api.call_count == 5


def test_indisponibilite_sans_diagnostic_refusee(api):
    api.side_effect = [ErreurProxmox("permissions")]
    r = lire(0, 100)
    r["diagnostics"].clear()
    with pytest.raises(RuntimeError, match="Contrat interne"):
        valider_resultat(r)


def test_liste_vide_et_horloge_croissante(api, monkeypatch):
    instants = iter([DEBUT, FIN])
    monkeypatch.setattr(module, "_maintenant", lambda: next(instants))
    r = collecter(api)
    assert r["statut"] == "complete" and r["executions"] == []
    assert r["provenance"]["fin_collecte_utc"] == FIN and not r["diagnostics"]


@pytest.mark.parametrize("statut,motif", [
    ("unexpected status", "statut_inconnu"), ("0", "statut_inconnu"),
    ("UNKNOWN", "statut_inconnu"), ("", "statut_inconnu"),
    ("unable to get last line from task log - prive", "lecture_statut_impossible"),
    ("WARNINGS:", "avertissement_invalide"), ("WARNINGS: -1", "avertissement_invalide"),
    ("WARNINGS: 1.5", "avertissement_invalide"), ("WARNINGS: 1 prive", "avertissement_invalide"),
    ("RUNNING", "statut_contradictoire"),
])
def test_motifs_indetermines(api, statut, motif):
    r = collecter(api, ligne(status=statut))
    e, = r["executions"]
    assert e["resultat"] == "indeterminee" and e["motif"] == motif
    assert e["fin_unix"] == 201 and "prive" not in repr(r)
    assert r["exploitabilite"] == "exploitable" and r["couverture"] == "limitee"


def test_fin_et_statut_independants(api):
    sans_fin = ligne(status="OK")
    del sans_fin["endtime"]
    r = collecter(api, sans_fin, ligne(2, endtime=99), ligne(3, status="archive creation failed"))
    assert {(e["resultat"], e["motif"]) for e in r["executions"]} == {
        ("indeterminee", "fin_invalide"), ("indeterminee", "statut_contradictoire"), ("echec", None),
    }
    assert "archive creation failed" not in repr(r)


@pytest.mark.parametrize("page_invalide", [[None, {}], [ligne(), ligne(status="failed")]])
def test_rejet_integral(api, page_invalide):
    r = collecter(api, *page_invalide)
    assert r["executions"] is None and r["statut"] == "indisponible"
    assert r["exploitabilite"] == r["noeuds"]["a"]["exploitabilite"] == "tout_rejete"
    assert r["couverture"] == r["noeuds"]["a"]["couverture"] == "inconnue"
    assert r["compteurs"]["pages"] == 1 and r["compteurs"]["rejetees"] == 2
    r["executions"] = []
    with pytest.raises(RuntimeError, match="Contrat interne"):
        valider_resultat(r)


def test_exploitabilite_par_noeud(api):
    api.side_effect = [nodes("a", "b", "c", "d"), [], [None], ErreurProxmox("permissions"),
                       [ligne(nom="d"), {}]]
    r = lire(0, 100)
    assert {nom: n["exploitabilite"] for nom, n in r["noeuds"].items()} == {
        "a": "vide", "b": "tout_rejete", "c": "aucune_page", "d": "exploitable",
    }
    assert r["exploitabilite"] == "exploitable" and r["statut"] == "partielle"
    assert [e["noeud"] for e in r["executions"]] == ["d"]


def test_page_vide_et_rejet_integral(api):
    api.side_effect = [nodes("a", "b"), [], [None]]
    r = lire(0, 100)
    assert r["exploitabilite"] == "tout_rejete" and r["executions"] is None
    assert r["noeuds"]["a"]["exploitabilite"] == "vide"
    r = collecter(api)
    assert r["exploitabilite"] == "vide" and r["executions"] == []


@pytest.mark.parametrize("modifier", [
    lambda r: r.update(exploitabilite="vide"),
    lambda r: r["noeuds"]["a"].update(exploitabilite="tout_rejete"),
    lambda r: r["executions"][0].update(motif="brut"),
    lambda r: r["executions"][0].update(motif="fin_invalide"),
    lambda r: r["executions"][0].update(motif=None),
])
def test_coherence_exploitabilite_et_motif(api, modifier):
    r = collecter(api, ligne(status="unknown"))
    modifier(r)
    with pytest.raises(RuntimeError, match="Contrat interne"):
        valider_resultat(r)
