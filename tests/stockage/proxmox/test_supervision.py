"""Assemblage public avec les quatre collecteurs et un transport entièrement simulé."""

from unittest.mock import Mock

import pytest

from labpilot.proxmox.proxmox_http import ErreurProxmox
from labpilot.stockage.proxmox import (
    collecte, collecte_historique, invites_sauvegardes, supervision, superviser_sauvegardes_proxmox as lire,
)
from .test_analyse_sauvegardes import CT, NOEUDS, REF, VM, archive, execution


STOCKAGES = [{"storage": "local", "content": "backup", "type": "dir"}]
TACHES = [{"id": "job", "enabled": True, "schedule": "daily", "vmid": "100"}]


@pytest.fixture(autouse=True)
def api(monkeypatch, interdire_commandes_stockage):
    client = Mock(spec_set=["lire_donnees"])
    monkeypatch.setattr(collecte, "_transport", lambda: client)
    monkeypatch.setattr(invites_sauvegardes, "_maintenant", lambda: REF)
    monkeypatch.setattr(collecte_historique, "_maintenant", lambda: "1970-01-01T00:16:40.000000Z")
    monkeypatch.setattr(supervision, "_maintenant", lambda: REF)
    return client.lire_donnees


@pytest.mark.parametrize("args,options", [
    ((), {}), ((0,), {}), ((100, 99), {}), ((False, 1), {}), ((0, 1.5), {}),
    ((0, 1), {"seuil_max_secondes": True}), ((0, 1), {"seuil_max_secondes": -1}),
    ((0, 1), {"autoriser_activation_stockage": 1}), ((0, 1), {"autoriser_activation_stockage": "oui"}),
])
def test_refus_avant_transport(api, args, options, monkeypatch):
    transport = Mock()
    monkeypatch.setattr(collecte, "_transport", transport)
    with pytest.raises((TypeError, ValueError)):
        lire(*args, **options)
    transport.assert_not_called()


def test_defaut_sans_activation_et_budgets(api):
    api.side_effect = [[VM], TACHES, STOCKAGES, NOEUDS, NOEUDS, []]
    r = lire(10, 999)
    appels = api.call_args_list
    assert [a.args[0] for a in appels] == [
        "/api2/json/cluster/resources?type=vm", "/api2/json/cluster/backup", "/api2/json/storage",
        "/api2/json/nodes", "/api2/json/nodes",
        "/api2/json/nodes/pve1/tasks?typefilter=vzdump&source=all&start=0&limit=100&since=10&until=999",
    ]
    assert all(a.kwargs["methode"] == "GET" for a in appels)
    budgets = [a.kwargs.get("budget") for a in appels]
    assert budgets[1] is None and budgets[2] is budgets[3]
    assert len({id(b) for b in budgets if b is not None}) == 4
    assert r["statut"] == "partielle" and r["activation_stockage_autorisee"] is False
    assert r["archives_non_attribuees"] is None
    assert r["synthese"]["archives"]["denominateur"] is None
    assert r["synthese"]["presence_archive"]["indeterminee"] == 1
    assert r["synthese"]["anciennete"]["non_demande"] == 1
    assert r["synthese"]["executions"]["denominateur"] == 0
    assert r["analyse"]["historique"]["non_attribuables"] == []
    assert r["analyse"]["reference_utc"] == "1970-01-01T00:16:40.000000Z"


def test_repartitions_et_preuves(api):
    invites = [VM, CT, dict(VM, vmid=102, template=1), dict(VM, vmid=103, template=None)]
    contenu = [archive(i) for i in range(12)] + [archive(12, vmid=102), archive(13, subtype="lxc")]
    historique = [execution(1, "", "group failed"), execution(2, "100", "OK"),
                  execution(3, "101", "RUNNING"), execution(4, "404", "WARNINGS: 1"),
                  execution(5, "101", "unexpected status")]
    api.side_effect = [invites, TACHES, STOCKAGES, NOEUDS, contenu, NOEUDS, historique]
    r = lire(0, 1000, seuil_max_secondes=99, autoriser_activation_stockage=True)
    assert api.call_args_list[4].args[0].endswith("/storage/local/content?content=backup")
    s = r["synthese"]
    assert s["invites"] == {"denominateur": 4, "machines": 2, "templates": 1, "indetermines": 1}
    assert s["couverture_programmee"] == {
        "denominateur": 2, "couverte": 1, "sans_tache_identifiee": 1, "indeterminee": 0,
    }
    assert s["presence_archive"] == {"denominateur": 2, "visible": 1, "aucune_visible": 1, "indeterminee": 0}
    assert s["anciennete"] == {
        "denominateur": 2, "depasse": 1, "non_depasse": 0, "indetermine": 1, "non_demande": 0,
    }
    assert s["archives"] == {"denominateur": 14, "non_attribuees": 2}
    assert {a["vmid"] for a in r["archives_non_attribuees"]} == {100, 102}
    assert s["executions"] == {"denominateur": 5, "succes": 1, "avertissement": 1,
                               "echec": 1, "en_cours": 1, "indeterminee": 1}
    assert {e["vmid_candidat"] for e in r["analyse"]["historique"]["non_attribuables"]} == {None, 404}
    assert "group failed" not in repr(r) and "UPID:" not in repr(r) and "local:backup" not in repr(r)


@pytest.mark.parametrize("seuil,depasse", [(0, 1), (100, 0)])
def test_complet(api, seuil, depasse):
    api.side_effect = [[VM], TACHES, STOCKAGES, NOEUDS, [archive()], NOEUDS, []]
    r = lire(0, 1000, seuil_max_secondes=seuil, autoriser_activation_stockage=True)
    assert r["statut"] == "complete"
    assert r["synthese"]["anciennete"]["depasse"] == depasse
    assert r["archives_non_attribuees"] == []


def test_indisponibilite_globale(api):
    api.side_effect = ErreurProxmox("tls")
    r = lire(0, 100)
    assert api.call_count == 4 and r["statut"] == "indisponible"
    assert all(v is None for groupe in r["synthese"].values() for v in groupe.values())
    assert all(b["diagnostics"] for b in r["collectes"].values())


def test_invites_indisponibles(api):
    api.side_effect = [ErreurProxmox("permissions"), [], STOCKAGES, NOEUDS, [archive()],
                       NOEUDS, [execution(1, "100", "OK")]]
    r = lire(0, 1000, autoriser_activation_stockage=True)
    assert r["analyse"]["machines"] is None and r["statut"] == "partielle"
    assert r["synthese"]["invites"]["denominateur"] is None
    assert len(r["archives_non_attribuees"]) == len(r["analyse"]["historique"]["non_attribuables"]) == 1


def test_erreurs_independantes(api):
    api.side_effect = [[VM], ErreurProxmox("permissions"), STOCKAGES, NOEUDS, [archive()], NOEUDS, [None]]
    r = lire(0, 1000, autoriser_activation_stockage=True)
    assert r["statut"] == "partielle"
    assert r["synthese"]["presence_archive"]["visible"] == 1
    assert r["synthese"]["couverture_programmee"]["indeterminee"] == 1
    assert r["synthese"]["executions"]["denominateur"] is None
    assert r["analyse"]["historique"]["exploitabilite"] == "tout_rejete"


@pytest.mark.parametrize("alterer", [
    lambda r: r.update(brut="test"), lambda r: r.update(statut="indisponible"),
    lambda r: r["synthese"]["invites"].update(denominateur=True),
    lambda r: r["synthese"]["anciennete"].update(indetermine=1),
    lambda r: r["analyse"]["machines"][0].update(brut="test"),
    lambda r: r["analyse"]["machines"][0]["archives"].update(candidates=["inconnue"]),
    lambda r: r["analyse"]["machines"][0]["couverture_programmee"].update(nombre=False),
    lambda r: r["analyse"]["historique"].update(non_attribuables=[]),
    lambda r: r.update(archives_non_attribuees=[]),
])
def test_rejet_sortie_incoherente(api, monkeypatch, alterer):
    api.side_effect = [[VM], [], STOCKAGES, NOEUDS, [archive(vmid=101)], NOEUDS, [execution(1, "", "OK")]]
    verifier = supervision._valider_sortie

    def verifier_apres_alteration(r, *args):
        alterer(r)
        verifier(r, *args)

    monkeypatch.setattr(supervision, "_valider_sortie", verifier_apres_alteration)
    with pytest.raises(RuntimeError, match="Contrat interne"):
        lire(0, 1000, autoriser_activation_stockage=True)
