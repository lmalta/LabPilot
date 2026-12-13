"""Les quatre contrats proviennent des collecteurs sous transport simulé."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from labpilot.proxmox.proxmox_http import ErreurProxmox
from labpilot.stockage.proxmox import (
    analyser_sauvegardes_proxmox as analyser, collecte, collecte_historique,
    historique_sauvegardes_proxmox, inventaire_invites_sauvegardes_proxmox,
    inventaire_sauvegardes_proxmox, inventaire_taches_sauvegarde_proxmox, invites_sauvegardes,
)


REF = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=1000)
VM = {"vmid": 100, "node": "pve1", "status": "stopped", "template": 0, "type": "qemu"}
CT = dict(VM, vmid=101, type="lxc", status="running", pool="lab")
NOEUDS = [{"node": "pve1", "status": "online"}]


def archive(i=1, **options):
    return {"volid": f"local:backup/{i}", "format": "vma", "subtype": "qemu", "vmid": 100,
            "ctime": 900, "size": 1024, **options}


def execution(i, cible, statut):
    ligne = {"upid": f"UPID:pve1:{i:08X}:00000001:00000064:vzdump:{cible}:prive@pve:",
             "node": "pve1", "type": "vzdump", "id": cible, "starttime": 100, "status": statut}
    if statut != "RUNNING":
        ligne["endtime"] = 120
    return ligne


@pytest.fixture
def entrees(monkeypatch, interdire_commandes_stockage):
    def fabriquer(taches=(), archives=(), historique=(), invites=(VM, CT)):
        client = Mock(spec_set=["lire_donnees"])
        monkeypatch.setattr(collecte, "_transport", lambda: client)
        monkeypatch.setattr(invites_sauvegardes, "_maintenant", lambda: REF)
        monkeypatch.setattr(collecte_historique, "_maintenant", lambda: "1970-01-01T00:16:40.000000Z")
        client.lire_donnees.side_effect = [
            list(invites), list(taches), [{"storage": "local", "content": "backup", "type": "dir"}],
            NOEUDS, list(archives), NOEUDS, historique if isinstance(historique, Exception) else list(historique),
        ]
        resultats = (inventaire_invites_sauvegardes_proxmox(), inventaire_taches_sauvegarde_proxmox(),
                     inventaire_sauvegardes_proxmox(True), historique_sauvegardes_proxmox(0, 1000))
        monkeypatch.setattr(collecte, "_transport", lambda: pytest.fail("Collecte pendant l’analyse"))
        return resultats
    return fabriquer


@pytest.mark.parametrize("options,vm,ct", [
    ({"all": 1}, "couverte", "couverte"),
    ({"all": 1, "enabled": False}, "sans_tache_identifiee", "sans_tache_identifiee"),
    ({"all": 1, "node": "pve2"}, "sans_tache_identifiee", "sans_tache_identifiee"),
    ({"vmid": "100", "node": "pve1"}, "couverte", "sans_tache_identifiee"),
    ({"exclude": "100"}, "sans_tache_identifiee", "couverte"),
    ({"all": 1, "exclude": "101"}, "couverte", "sans_tache_identifiee"),
    ({"pool": "lab"}, "indeterminee", "couverte"),
    ({"pool": "autre"}, "indeterminee", "sans_tache_identifiee"),
    ({"all": 0, "exclude": "100"}, "indeterminee", "indeterminee"),
    ({"all": 1, "node": None}, "indeterminee", "indeterminee"),
    ({}, "indeterminee", "indeterminee"),
])
def test_selections(entrees, options, vm, ct):
    tache = {"id": "job", "enabled": True, "schedule": "daily", **options}
    r = analyser(*entrees([tache]), REF)
    assert [m["couverture_programmee"]["etat"] for m in r["machines"]] == [vm, ct]
    assert [m["etat"] for m in r["machines"]] == ["stopped", "running"]
    assert all(m["archives"]["etat"] == "aucune_visible" for m in r["machines"])


def test_activation_et_noeud_inconnus(entrees):
    r = analyser(*entrees([{"id": "job", "schedule": "daily", "vmid": "100"}]), REF)
    assert r["machines"][0]["couverture_programmee"]["incertaines"] == ["job"]
    assert r["machines"][1]["couverture_programmee"]["etat"] == "sans_tache_identifiee"
    taches = [{"id": "job", "all": True, "enabled": True, "schedule": "daily", "node": "pve1"}]
    r = analyser(*entrees(taches, invites=[dict(VM, node=None)]), REF)
    assert r["machines"][0]["couverture_programmee"]["etat"] == "indeterminee"


def test_categories_et_preuves_bornees(entrees):
    taches = [{"id": f"job{i}", "enabled": True, "schedule": "daily", "all": True} for i in range(12)]
    args = entrees(taches, [archive(i) for i in range(12)],
                   invites=[VM, dict(CT, template=True), dict(CT, vmid=102, template=None)])
    copie = deepcopy(args)
    r = analyser(*args, REF)
    assert r == analyser(*args, REF) and copie == args
    m, = r["machines"]
    assert r["templates"] == [{"vmid": 101, "type": "lxc"}]
    assert r["indetermines"] == [{"vmid": 102, "type": "lxc"}]
    assert m["couverture_programmee"]["nombre"] == m["archives"]["nombre_a_cette_date"] == 12
    assert len(m["couverture_programmee"]["taches"]) == len(m["archives"]["archives_a_cette_date"]) == 8


def test_preuves_partielles(entrees):
    r = analyser(*entrees([None, {"id": "j", "enabled": True, "schedule": "daily", "vmid": "100"}], [archive(), None]), REF, 1)
    vm, ct = r["machines"]
    assert vm["couverture_programmee"]["etat"] == "couverte"
    assert vm["archives"]["etat"] == "visible" and vm["archives"]["anciennete_secondes"] == 100
    assert vm["archives"]["seuil_depasse"] is None
    assert ct["couverture_programmee"]["etat"] == ct["archives"]["etat"] == "indeterminee"


@pytest.mark.parametrize("seuil,depasse", [(None, None), (0, True), (99, True), (100, False), (101, False)])
def test_age_et_seuil(entrees, seuil, depasse):
    args = entrees(archives=[archive(), archive(2), archive(3, ctime=800), archive(4, subtype="lxc")])
    r = analyser(*args, REF, seuil)
    a = r["machines"][0]["archives"]
    assert a["nombre_candidates"] == 3 and a["nombre_a_cette_date"] == 2
    assert a["anciennete_secondes"] == 100 and a["seuil_depasse"] is depasse
    assert r["machines"][1]["archives"]["etat"] == "aucune_visible"
    assert analyser(*args, REF.replace(microsecond=1), 100)["machines"][0]["archives"]["seuil_depasse"]


@pytest.mark.parametrize("date", [None, -1, True, 1001, "900"])
def test_dates_inexploitables(entrees, date):
    r = analyser(*entrees(archives=[archive(ctime=date)]), REF, 1)
    a = r["machines"][0]["archives"]
    assert a["etat"] == "visible" and a["anciennete_secondes"] is a["seuil_depasse"] is None
    assert a["dates_futures"] + a["dates_inconnues"] == 1


def test_absences_et_identite_ambigue(entrees):
    sans_date = archive(2)
    del sans_date["ctime"]
    sans_type = archive(3, vmid=101)
    del sans_type["subtype"]
    r = analyser(*entrees(archives=[archive(), sans_date, sans_type]), REF, 99)
    vm, ct = r["machines"]
    assert vm["archives"]["anciennete_secondes"] == 100 and vm["archives"]["seuil_depasse"] is None
    assert ct["archives"]["etat"] == "indeterminee"


def test_historique_sans_attribution_certaine(entrees):
    lignes = [execution(i, "100", s) for i, s in enumerate(["OK", "WARNINGS: 1", "RUNNING", "unexpected status"])]
    lignes += [execution(5, "", "group failed"), execution(6, "999", "failed"), execution(7, "101", "failed")]
    r = analyser(*entrees(historique=lignes), REF)
    vm, ct = r["machines"]
    assert {e["resultat"] for e in vm["executions_candidates"]} == {
        "succes", "avertissement", "en_cours", "indeterminee",
    }
    assert any(e["motif"] == "statut_inconnu" for e in vm["executions_candidates"])
    assert [e["resultat"] for e in ct["executions_candidates"]] == ["echec"]
    assert {e["vmid_candidat"] for e in r["historique"]["non_attribuables"]} == {None, 999}
    assert "prive" not in repr(r) and "failed" not in repr(r)


@pytest.mark.parametrize("lignes,etat", [([], "vide"), ([None], "tout_rejete"), (ErreurProxmox("tls"), "aucune_page")])
def test_historique_inexploitable(entrees, lignes, etat):
    r = analyser(*entrees(historique=lignes), REF)
    assert r["historique"]["exploitabilite"] == etat
    assert r["machines"][0]["executions_candidates"] == ([] if etat == "vide" else None)


@pytest.mark.parametrize("reference,seuil", [(REF.replace(tzinfo=None), None), (None, 0), (REF, -1), (REF, True), (REF, 0.1)])
def test_parametres(entrees, reference, seuil):
    with pytest.raises(ValueError):
        analyser(*entrees(), reference, seuil)


@pytest.mark.parametrize("modifier", [
    lambda a: a[0]["provenance"].update(equipement="autre"),
    lambda a: a[1]["perimetre"].update(equipement="autre"),
    lambda a: a[2].update(statut="indisponible"),
    lambda a: a[3].update(exploitabilite="tout_rejete"),
])
def test_contrats_incompatibles(entrees, modifier):
    args = entrees()
    modifier(args)
    with pytest.raises(ValueError):
        analyser(*args, REF)


def test_tailles_publiques_sans_mutation(entrees):
    args = entrees(archives=[archive(size=2**64 + 1, **{"approximate-size": 2**64})])
    attributs = args[2]["sections"]["sauvegardes"]["ressources"][0]["attributs"]
    assert analyser(*args, REF)["machines"][0]["archives"]["etat"] == "visible"
    assert attributs["taille_rapportee_octets"]["valeur"] == str(2**64 + 1)
    assert attributs["taille_approximative_octets"]["valeur"] == str(2**64)
    attributs["taille_rapportee_octets"]["valeur"] = "01"
    with pytest.raises(ValueError):
        analyser(*args, REF)


def test_inventaires_indisponibles(entrees):
    r = analyser(*entrees(taches=[None], archives=[None]), REF)
    assert r["machines"][0]["couverture_programmee"]["etat"] == "indeterminee"
    assert r["machines"][0]["archives"]["etat"] == "indeterminee"
    r = analyser(*entrees(invites=[None], historique=[execution(1, "100", "OK")]), REF)
    assert r["machines"] is r["templates"] is r["indetermines"] is None
    assert len(r["historique"]["non_attribuables"]) == 1


def test_identite_partielle_sans_elargissement(entrees):
    a = archive()
    del a["vmid"]
    vm, ct = analyser(*entrees(archives=[a]), REF)["machines"]
    assert vm["archives"]["etat"] == "indeterminee"
    assert ct["archives"]["etat"] == "aucune_visible"


def test_selection_falsifiee_refusee(entrees):
    args = entrees(taches=[{"id": "job", "enabled": True, "vmid": "100"}])
    args[1]["sections"]["taches"]["ressources"][0]["attributs"]["selection"]["valeur"] = "toutes"
    with pytest.raises(ValueError):
        analyser(*args, REF)


def test_independance_des_dimensions(entrees):
    r = analyser(*entrees(taches=[{"id": "job", "enabled": True, "all": True}],
                          archives=[archive(ctime=100)], historique=[execution(1, "", "failed")]), REF)
    vm, ct = r["machines"]
    assert vm["archives"]["etat"] == "visible" and ct["archives"]["etat"] == "aucune_visible"
    assert vm["executions_candidates"] == ct["executions_candidates"] == []
    assert r["historique"]["non_attribuables"][0]["resultat"] == "echec"


@pytest.mark.parametrize("options", [{}, {"schedule": None}, {"schedule": ""},
                                     {"schedule": "invalide"}, {"next-run": 1500}])
def test_planification_inexploitable(entrees, options):
    tache = {"id": "job", "enabled": True, "vmid": "100", **options}
    vm, ct = analyser(*entrees([tache]), REF)["machines"]
    couverture = vm["couverture_programmee"]
    assert couverture["etat"] == "indeterminee"
    assert couverture["taches"] == [] and couverture["incertaines"] == ["job"]
    assert ct["couverture_programmee"]["incertaines"] == []


def test_planification_connue_independante(entrees):
    taches = [{"id": "sans", "enabled": True, "all": True},
              {"id": "valide", "enabled": True, "schedule": "mon..fri 03:15", "all": True},
              {"id": "inactive", "enabled": False, "all": True}]
    couverture = analyser(*entrees(taches), REF)["machines"][0]["couverture_programmee"]
    assert couverture["etat"] == "couverte"
    assert couverture["taches"] == ["valide"] and couverture["incertaines"] == ["sans"]
