import json
import subprocess

import pytest

from labpilot.stockage.linux import stockage_blocs, stockage_local
from labpilot.stockage import stockage_processus
from labpilot.stockage.stockage_budget import BudgetStockage


pytestmark = pytest.mark.usefixtures("interdire_commandes_stockage")


def inventaire(monkeypatch, lignes, diagnostic=None):
    monkeypatch.setattr(stockage_blocs, "_collecter_lsblk", lambda: (lignes, diagnostic))
    return stockage_local.etat_blocs_locaux()


def test_disque_partitions_et_precision(donnees_stockage, monkeypatch):
    disque = donnees_stockage.bloc(model="  Modèle exemple  ", size="9007199254740993", rm="1", ro=0, children=[
        donnees_stockage.bloc("sda1", "8:1", "part", pkname="sda", size=512),
        donnees_stockage.bloc("sda2", "8:2", "part", pkname="sda", size=0),
    ])
    resultat = inventaire(monkeypatch, [disque])
    assert resultat["statut"] == "complete" and resultat["diagnostics"] == []
    sortie = donnees_stockage.ressources(json.loads(json.dumps(resultat, allow_nan=False)))
    assert list(sortie) == ["8:0", "8:1", "8:2"]
    parent = sortie["8:0"]
    assert parent["identite"]["type_ressource"] == "bloc"
    assert parent["attributs"]["genre_bloc"]["valeur"] == "disk"
    assert parent["attributs"]["nom"]["valeur"] == "sda"
    assert parent["attributs"]["modele"]["valeur"] == "Modèle exemple"
    assert parent["attributs"]["amovible"]["valeur"] is True
    assert parent["attributs"]["lecture_seule"]["valeur"] is False
    capacite = parent["capacites"]["capacite_totale_octets"]
    assert capacite["valeur"] == "9007199254740993"
    assert capacite["provenance"]["perimetre_mesure"] == {
        "ressource": parent["identite"], "portee": "bloc_adressable", "nature": "logique",
    }
    assert sortie["8:2"]["capacites"]["capacite_totale_octets"]["valeur"] == "0"
    for identifiant in ("8:1", "8:2"):
        relation, = donnees_stockage.liens(sortie[identifiant])
        assert relation["type"] == "partition_de" and relation["etat"] == "confirmee"
        assert relation["cible"] == parent["identite"]
        assert relation["provenance"]["preuve"] == "arbre_lsblk"
    assert set(resultat) == {"statut", "perimetre", "sections", "diagnostics"}
    assert parent["sante"]["etat"] == "non_demande"


def test_topologie_multicouche_et_deduplication_deterministe(donnees_stockage, monkeypatch):
    lv = donnees_stockage.bloc("vg-lv", "253:2", "lvm", kname="dm-2", pkname="md0")
    raid = donnees_stockage.bloc("md0", "9:0", "raid1", children=[lv], pkname="dm-0")
    multipath = donnees_stockage.bloc("mpatha", "253:0", "mpath", kname="dm-0", pkname="sda", children=[raid])
    disques = [donnees_stockage.bloc(children=[multipath]), donnees_stockage.bloc("sdb", "8:16", children=[multipath])]
    lignes = [*disques, donnees_stockage.bloc("loop0", "7:0", "loop"), donnees_stockage.bloc("vda", "252:0")]
    resultat = inventaire(monkeypatch, lignes)
    assert resultat["statut"] == "complete"
    assert json.dumps(resultat) == json.dumps(inventaire(monkeypatch, list(reversed(lignes))))
    sortie = donnees_stockage.ressources(resultat)
    assert len(sortie) == 7
    assert sortie["7:0"]["identite"]["type_ressource"] == "loop"
    assert sortie["252:0"]["identite"]["type_ressource"] == "bloc"
    for identifiant, type_, parents in [
        ("253:0", "multipath", {"8:0", "8:16"}),
        ("9:0", "raid_logiciel", {"253:0"}),
        ("253:2", "device_mapper", {"9:0"}),
    ]:
        ressource = sortie[identifiant]
        assert ressource["identite"]["type_ressource"] == type_
        assert {lien["cible"]["identifiant_natif"] for lien in donnees_stockage.liens(ressource)} == parents
        assert all(lien["type"] == "adosse_a" and lien["etat"] == "confirmee" for lien in donnees_stockage.liens(ressource))


def test_pkname_recoupe_hors_arbre_et_reference_introuvable(donnees_stockage, monkeypatch):
    resultat = inventaire(monkeypatch, [donnees_stockage.bloc(), donnees_stockage.bloc("sda1", "8:1", "part", pkname="sda"),
                                        donnees_stockage.bloc("sdc1", "8:33", "part", pkname="sdc")])
    sortie = donnees_stockage.ressources(resultat)
    relation, = donnees_stockage.liens(sortie["8:1"])
    assert relation["provenance"]["preuve"] == "pkname_recoupe"
    relation, = donnees_stockage.liens(sortie["8:33"])
    assert relation["etat"] == "non_resolue" and relation["cible"] == {"reference_native": "sdc"}
    assert resultat["statut"] == "partielle"
    assert "relation_non_resolue" in donnees_stockage.codes(resultat)


def test_partition_sans_reference(donnees_stockage, monkeypatch):
    resultat = inventaire(monkeypatch, [donnees_stockage.bloc("sda1", "8:1", "part")])
    assert donnees_stockage.ressources(resultat)["8:1"]["relations"] == {"etat": "inconnu", "valeur": None}
    assert resultat["statut"] == "partielle"


def test_sources_incoherentes_et_identite_contradictoire(donnees_stockage, monkeypatch):
    enfant = donnees_stockage.bloc("sda1", "8:1", "part", pkname="sdb")
    lignes = [donnees_stockage.bloc(children=[enfant]), donnees_stockage.bloc("sdb", "8:16"), donnees_stockage.bloc("sdc", "8:32"), donnees_stockage.bloc("sdc", "8:32", size=2)]
    resultat = inventaire(monkeypatch, lignes)
    assert resultat == inventaire(monkeypatch, list(reversed(lignes)))
    sortie = donnees_stockage.ressources(resultat)
    assert set(sortie) == {"8:0", "8:1", "8:16"}
    assert all(lien["etat"] == "non_resolue" for lien in donnees_stockage.liens(sortie["8:1"]))
    assert {lien["cible"]["reference_native"] for lien in donnees_stockage.liens(sortie["8:1"])} == {"8:0", "8:16"}
    assert resultat["sections"]["blocs"]["nombre_rejets"] == 2
    assert {"identites_bloc_contradictoires", "topologie_bloc_incoherente", "lignes_rejetees"} <= donnees_stockage.codes(resultat)


def test_enfant_conserve_si_parent_rejete_et_nom_noyau_ambigu(donnees_stockage, monkeypatch):
    resultat = inventaire(monkeypatch, [donnees_stockage.bloc(children=[donnees_stockage.bloc("sda1", "8:1", "part", pkname="sda")]),
                                        donnees_stockage.bloc("autre", "8:16", kname="sda")])
    sortie = donnees_stockage.ressources(resultat)
    assert set(sortie) == {"8:1"}
    assert all(lien["etat"] == "non_resolue" for lien in donnees_stockage.liens(sortie["8:1"]))
    assert resultat["sections"]["blocs"]["nombre_rejets"] == 2


def test_un_nom_noyau_contradictoire_ne_confirme_pas_un_autre_bloc(donnees_stockage, monkeypatch):
    resultat = inventaire(monkeypatch, [
        donnees_stockage.bloc(), donnees_stockage.bloc(kname="sdb"), donnees_stockage.bloc("autre", "8:16", kname="sdb"),
        donnees_stockage.bloc("sdb1", "8:17", "part", pkname="sdb"),
    ])
    sortie = donnees_stockage.ressources(resultat)
    assert set(sortie) == {"8:17"}
    relation, = donnees_stockage.liens(sortie["8:17"])
    assert relation["etat"] == "non_resolue"
    assert resultat["sections"]["blocs"]["nombre_rejets"] == 3


def test_cycle_dans_les_identites_repetees(donnees_stockage, monkeypatch):
    resultat = inventaire(monkeypatch, [donnees_stockage.bloc(children=[donnees_stockage.bloc("dm-0", "253:0", "dm", children=[donnees_stockage.bloc()])])])
    assert resultat["statut"] == "partielle"
    assert "topologie_bloc_incoherente" in donnees_stockage.codes(resultat)
    assert all(lien["etat"] == "non_resolue" for ressource in donnees_stockage.ressources(resultat).values() for lien in donnees_stockage.liens(ressource))


@pytest.mark.parametrize("attributs", [
    {"maj:min": "8:01"}, {"maj:min": "4294967296:0"}, {"maj:min": 80}, {"maj:min": "a:b"},
    {"size": True}, {"size": -1}, {"size": 1.0}, {"size": 2**128}, {"size": "1.5"}, {"size": "1e4"},
])
def test_rejet_d_identifiant_ou_capacite(donnees_stockage, monkeypatch, attributs):
    lignes = [donnees_stockage.bloc("sdb", "8:16", **{k: v for k, v in attributs.items() if k != "maj:min"})]
    lignes[0].update(attributs)
    resultat = inventaire(monkeypatch, [donnees_stockage.bloc(), *lignes])
    assert resultat["statut"] == "partielle"
    assert set(donnees_stockage.ressources(resultat)) == {"8:0"}
    assert resultat["sections"]["blocs"]["nombre_rejets"] == 1
    assert "lignes_rejetees" in donnees_stockage.codes(resultat)


def test_absence_et_donnees_anciennes_complementaires(donnees_stockage, monkeypatch):
    minimal = {"maj:min": "8:0", "rm": 1, "ro": "1"}
    incomplet = inventaire(monkeypatch, [minimal])
    sortie = donnees_stockage.ressources(incomplet)["8:0"]
    assert incomplet["statut"] == "partielle"
    assert sortie["capacites"]["capacite_totale_octets"] == {"etat": "inconnu", "valeur": None}
    assert sortie["attributs"]["genre_bloc"]["etat"] == "inconnu"
    assert sortie["attributs"]["modele"]["etat"] == "inconnu"
    complet = inventaire(monkeypatch, [minimal, donnees_stockage.bloc(rm=True, ro=True)])
    assert complet["statut"] == "complete" and len(donnees_stockage.ressources(complet)) == 1


def test_vide_rejet_integral_et_enfants_invalides(donnees_stockage, monkeypatch):
    vide = inventaire(monkeypatch, [])
    assert vide["statut"] == "complete" and vide["sections"]["blocs"]["ressources"] == []
    rejete = inventaire(monkeypatch, [None, {}])
    assert rejete["statut"] == "indisponible" and rejete["sections"]["blocs"]["ressources"] is None
    assert rejete["sections"]["blocs"]["nombre_rejets"] == 2
    invalide = inventaire(monkeypatch, [donnees_stockage.bloc(children="masqué")])
    assert invalide["statut"] == "partielle" and set(donnees_stockage.ressources(invalide)) == {"8:0"}
    assert "topologie_bloc_incoherente" in donnees_stockage.codes(invalide)


def test_confidentialite_et_champs_autorises(donnees_stockage, monkeypatch):
    brut = donnees_stockage.bloc("loop0", "7:0", "loop", model="/home/confidentiel/image", serial="SERIE-A-MASQUER",
                wwn="WWN-A-MASQUER", backing_file="/chemin-confidentiel", options="cle-secrete")
    brut["pkname"] = "//serveur/partage-prive"
    resultat = inventaire(monkeypatch, [brut])
    sortie = donnees_stockage.ressources(resultat)["7:0"]
    assert sortie["attributs"]["modele"]["etat"] == "inconnu"
    assert set(sortie["attributs"]) == {"nom", "genre_bloc", "modele", "amovible", "lecture_seule"}
    rendu = json.dumps(resultat)
    assert all(marqueur not in rendu for marqueur in ("confidentiel", "MASQUER", "cle-secrete", "partage-prive"))


def test_commande_fixe_environnement_et_lecture_bornee(donnees_stockage, simuler_processus_stockage):
    processus, appels, tailles = simuler_processus_stockage(json.dumps({"blockdevices": [donnees_stockage.bloc()]}).encode())
    resultat = stockage_local.etat_blocs_locaux()
    assert resultat["statut"] == "complete" and set(donnees_stockage.ressources(resultat)) == {"8:0"}
    assert appels == [((('/usr/bin/lsblk', '--json', '--bytes', '--tree', '--output',
                         'NAME,KNAME,TYPE,MAJ:MIN,PKNAME,SIZE,MODEL,RM,RO'),), {
        "stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE,
        "shell": False, "env": {"LC_ALL": "C", "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}, "cwd": "/",
        "start_new_session": True,
    })]
    assert max(taille for demandes in tailles.values() for taille in demandes) <= 65536
    assert processus.stdout.ferme and processus.stderr.ferme and not processus.tue
    assert processus.verifications_groupe == [processus.pid]
    assert processus.signaux_groupe == [] and stockage_processus._PROCESSUS_RESIDUELS.get("lsblk") is None
    assert len(processus.attentes) == 1 and 0 <= processus.attentes[0] <= 2


@pytest.mark.parametrize("stdout,stderr,retour,code", [
    (b"", b"lsblk: unknown column: DONNEE_PRIVEE", 1, "format_non_supporte"),
    (b"", b"lsblk: /DONNEE_PRIVEE: Permission denied", 1, "permissions_insuffisantes"),
    (b"", b"DONNEE_PRIVEE", 1, "echec_commande"),
    (b"DONNEE_PRIVEE", b"", 0, "structure_invalide"),
    (b'{"blockdevices": null}', b"", 0, "structure_invalide"),
    (b'{"blockdevices": [], "blockdevices": []}', b"", 0, "structure_invalide"),
    (b'{"blockdevices": [NaN]}', b"", 0, "structure_invalide"),
    (b'\xff', b"", 0, "structure_invalide"),
])
def test_echec_ou_structure_de_commande(donnees_stockage, simuler_processus_stockage, stdout, stderr, retour, code):
    simuler_processus_stockage(stdout, stderr, retour)
    resultat = stockage_local.etat_blocs_locaux()
    assert resultat["statut"] == "indisponible" and code in donnees_stockage.codes(resultat)
    assert "DONNEE_PRIVEE" not in json.dumps(resultat)


@pytest.mark.parametrize("stderr,code,couverture,diagnostic_couverture", [
    (b"lsblk: /prive: Permission denied", "permissions_insuffisantes", "limitee", "couverture_limitee"),
    (b"avertissement non reconnu avec texte prive", "avertissement_lsblk", "inconnue", "couverture_non_etablie"),
])
def test_stdout_exploitable_malgre_avertissement(donnees_stockage, simuler_processus_stockage, stderr, code, couverture, diagnostic_couverture):
    simuler_processus_stockage(json.dumps({"blockdevices": [donnees_stockage.bloc()]}).encode(), stderr)
    resultat = stockage_local.etat_blocs_locaux()
    assert resultat["statut"] == "partielle" and set(donnees_stockage.ressources(resultat)) == {"8:0"}
    assert resultat["sections"]["blocs"]["couverture"] == couverture
    assert {code, diagnostic_couverture, "relations_bloc_incompletes"} <= donnees_stockage.codes(resultat)
    assert donnees_stockage.ressources(resultat)["8:0"]["relations"]["etat"] == "inconnu"
    assert "prive" not in json.dumps(resultat)


def test_parent_rejete_sans_reference_exploitable(donnees_stockage, monkeypatch):
    enfant = donnees_stockage.bloc("dm-0", "253:0", "dm")
    parent = {"maj:min": "DONNEE_PRIVEE", "kname": "/chemin-prive", "children": [enfant]}
    resultat = inventaire(monkeypatch, [parent, donnees_stockage.bloc()])
    sortie = donnees_stockage.ressources(resultat)
    assert resultat["statut"] == "partielle"
    assert resultat["sections"]["blocs"]["couverture"] == "limitee"
    assert set(sortie) == {"253:0", "8:0"}
    assert sortie["253:0"]["relations"] == {"etat": "inconnu", "valeur": None}
    assert donnees_stockage.liens(sortie["8:0"]) == []
    assert {"code": "relations_bloc_incompletes", "niveau": "limitation", "section": "blocs",
            "ressource": sortie["253:0"]["identite"], "champ": "relations"} in resultat["diagnostics"]
    assert "DONNEE_PRIVEE" not in json.dumps(resultat) and "chemin-prive" not in json.dumps(resultat)


def test_lien_confirme_conserve_avec_une_autre_dependance_inconnue(donnees_stockage, monkeypatch):
    enfant = donnees_stockage.bloc("dm-0", "253:0", "dm")
    resultat = inventaire(monkeypatch, [donnees_stockage.bloc(children=[enfant]), {"children": [enfant]}])
    sortie = donnees_stockage.ressources(resultat)
    relation, = donnees_stockage.liens(sortie["253:0"])
    assert relation["etat"] == "confirmee" and relation["cible"] == sortie["8:0"]["identite"]
    assert "relations_bloc_incompletes" in donnees_stockage.codes(resultat)


@pytest.mark.parametrize("imbrique", [False, True])
def test_classification_inconnue_et_couverture_complete(donnees_stockage, monkeypatch, imbrique):
    inconnu = donnees_stockage.bloc("inconnu0", "253:0", "TYPE-PRIVE")
    resultat = inventaire(monkeypatch, [donnees_stockage.bloc(children=[inconnu])] if imbrique else [inconnu])
    sortie = donnees_stockage.ressources(resultat)["253:0"]
    assert resultat["statut"] == "partielle"
    assert resultat["sections"]["blocs"]["couverture"] == "complete"
    assert sortie["identite"]["type_ressource"] == "bloc"
    assert sortie["attributs"]["genre_bloc"]["etat"] == "inconnu"
    assert {"classification_bloc_inconnue", "relations_bloc_incompletes"} <= donnees_stockage.codes(resultat)
    assert "TYPE-PRIVE" not in json.dumps(resultat)
    if imbrique:
        relation, = donnees_stockage.liens(sortie)
        assert relation["etat"] == "confirmee"
    else:
        assert sortie["relations"] == {"etat": "inconnu", "valeur": None}


def test_sortie_vide_avec_avertissement_non_caracterise(simuler_processus_stockage):
    simuler_processus_stockage(stderr=b"avertissement")
    resultat = stockage_local.etat_blocs_locaux()
    section = resultat["sections"]["blocs"]
    assert resultat["statut"] == "indisponible"
    assert (section["etat"], section["couverture"], section["ressources"]) == ("inconnu", "inconnue", None)


def _refus(budget, code):
    sections, diagnostics, observations = stockage_blocs._observer_blocs(budget=budget, inclure_observations=True)
    assert sections["blocs"] == {
        "etat": "indisponible", "couverture": "inconnue", "ressources": None, "nombre_rejets": 0,
    }
    assert diagnostics == [{"section": "blocs", "code": code}]
    assert observations == ()
    assert not stockage_processus._VERROU_LSBLK.locked()


@pytest.mark.parametrize("stderr", [b"", b"avertissement prive"])
def test_racine_topologie_et_observations(monkeypatch, donnees_stockage, simuler_processus_stockage, stderr):
    partition = donnees_stockage.bloc("sda1", "8:1", "part", pkname="sda")
    disque = donnees_stockage.bloc(kname="sda", children=[partition])
    sortie = json.dumps({"blockdevices": [disque]}).encode()
    simuler_processus_stockage(sortie, stderr)
    reference = stockage_blocs._observer_blocs(inclure_observations=True)
    assert [b.maj_min for b in reference[2]] == ["8:0", "8:1"]
    assert reference[2][0].kname == "sda" and reference[2][1].adosse
    budget = BudgetStockage.creer(horloge=lambda: 42)
    lancer = stockage_processus._executer_processus

    def verifier(famille, executables, arguments, echeance, **options):
        assert options["budget"] is budget and echeance == 44
        assert stockage_processus._VERROU_LSBLK.locked()
        return lancer(famille, executables, arguments, echeance, **options)

    monkeypatch.setattr(stockage_processus, "_executer_processus", verifier)
    for indices in (True, False):
        _, appels, _ = simuler_processus_stockage(sortie, stderr)
        if indices:
            assert stockage_blocs._observer_blocs(budget=budget, inclure_observations=True) == reference
        else:
            assert stockage_blocs._inventaire_blocs(budget=budget) == reference[:2]
        assert len(appels) == 1 and not stockage_processus._VERROU_LSBLK.locked()
    assert budget.octets_consommes == 2 * (len(sortie) + len(stderr))


@pytest.mark.parametrize("duree,capacite,code", [
    (0, 100, "budget_global_temps_epuise"), (0.2, 100, "reserve_nettoyage_insuffisante"),
    (18, 0, "budget_global_volume_epuise"),
])
def test_refus_sans_lancement(duree, capacite, code):
    budget = BudgetStockage.creer(duree, capacite=capacite, horloge=lambda: 42)
    _refus(budget, code)
    assert budget.octets_consommes == 0


@pytest.mark.parametrize("duree,attente,code", [
    (1, 0.8, "budget_global_temps_epuise"), (18, 2, "delai_depasse"),
])
def test_delai_et_residuel(simuler_processus_stockage, duree, attente, code):
    budget = BudgetStockage.creer(duree, horloge=lambda: 42)
    enfant, appels, _ = simuler_processus_stockage(b"prive", bloque=True)
    _refus(budget, code)
    assert enfant.attentes == pytest.approx([attente, 0.2])
    _refus(budget, "processus_lsblk_residuel")
    assert len(appels) == 1 and budget.octets_consommes == 5


@pytest.mark.parametrize("suffixe", [b"", b"prive"])
def test_limite_exacte_ou_rapport_tronque(simuler_processus_stockage, suffixe):
    sortie = b'{"blockdevices":[]}'
    budget = BudgetStockage.creer(capacite=len(sortie) + 1, horloge=lambda: 42)
    budget.consommer(1)
    enfant, appels, lectures = simuler_processus_stockage(sortie + suffixe, b"prive")
    _refus(budget, "budget_global_volume_epuise")
    _refus(budget, "budget_global_volume_epuise")
    assert budget.octets_restants == 0 and lectures == {10: [len(sortie)]}
    assert len(appels) == 1 and enfant.stdout.ferme and enfant.stderr.ferme


@pytest.mark.parametrize("stdout,stderr,retour,code", [
    (b"prive", b"", 0, "structure_invalide"),
    (b'{"blockdevices":[],"blockdevices":[]}', b"", 0, "structure_invalide"),
    (b"prive", b"lsblk: prive: Permission denied", 1, "permissions_insuffisantes"),
    (b"", b"lsblk: unknown column prive", 1, "format_non_supporte"),
    (b"prive", b"erreur privee", 1, "echec_commande"),
])
def test_debit_des_rejets(simuler_processus_stockage, stdout, stderr, retour, code):
    budget = BudgetStockage.creer(horloge=lambda: 42)
    simuler_processus_stockage(stdout, stderr, retour)
    _refus(budget, code)
    assert budget.octets_consommes == len(stdout) + len(stderr)


@pytest.mark.parametrize("phase", ["lecture", "nettoyage"])
def test_expiration_et_conservation(monkeypatch, simuler_processus_stockage, donnees_stockage, phase):
    instant = 42
    budget = BudgetStockage.creer(1, horloge=lambda: instant)
    sortie = json.dumps({"blockdevices": [donnees_stockage.bloc()]}).encode()
    _, appels, _ = simuler_processus_stockage(sortie)
    cible, nom = (stockage_processus.os, "read") if phase == "lecture" else (stockage_processus, "_nettoyer_processus")
    operation = getattr(cible, nom)

    def expirer(*args):
        nonlocal instant
        resultat = operation(*args)
        instant = 44
        return resultat

    monkeypatch.setattr(cible, nom, expirer)
    if phase == "lecture":
        _refus(budget, "budget_global_temps_epuise")
    else:
        sections, diagnostics, indices = stockage_blocs._observer_blocs(budget=budget, inclure_observations=True)
        assert sections["blocs"]["couverture"] == "complete" and not diagnostics
        assert len(sections["blocs"]["ressources"]) == len(indices) == 1
    _refus(budget, "budget_global_temps_epuise")
    assert budget.octets_consommes == len(sortie) and len(appels) == 1


def test_verrou_occupe_avec_budget():
    budget = BudgetStockage.creer(horloge=lambda: 42)
    with stockage_processus._VERROU_LSBLK:
        assert stockage_blocs._collecter_lsblk(budget=budget) == (None, "collecte_lsblk_en_cours")
        assert stockage_processus._VERROU_LSBLK.locked()
    assert budget.octets_consommes == 0
