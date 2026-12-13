"""Intégration SMART et inventaire historique avec accès Linux entièrement simulés."""

import json
from dataclasses import replace
from os import makedev

import pytest

from labpilot.stockage.linux import stockage_blocs, stockage_local, stockage_lvm, stockage_montages
from labpilot.stockage import stockage_processus
from labpilot.stockage.smart import stockage_smart_assemblage
from labpilot.stockage.zfs import stockage_zfs, stockage_zfs_datasets, stockage_zfs_topologie
from labpilot.stockage.stockage_budget import BudgetStockage
from labpilot.stockage.linux.stockage_linux_commun import _identite_locale
from labpilot.stockage.smart.stockage_smart_budget import BudgetSmart
from labpilot.stockage.smart.stockage_smart_assemblage import SimulationSmart
from labpilot.stockage.smart.stockage_smart_rapport import CodeSmart, interpreter_rapport
from tests.stockage.linux.test_stockage_montages import compteurs_fs, montage
from tests.stockage.smart.test_stockage_smart import _DISKSEQ, _DISQUE, borne
from tests.stockage.smart.test_stockage_smart_collecte import (
    _ATA, _HOTE_PHYSIQUE, _VERSION, ata, enveloppe, identite, interdire_acces_reels, json_octets, rapport,
    simuler_commandes, trois_identites,
)
from tests.stockage.zfs.test_stockage_zfs_topologie import rapport as rapport_topologie


def disque(kname="sda", maj_min="8:0", genre="disk"):
    return {"name": kname, "kname": kname, "maj:min": maj_min, "type": genre, "size": 4096}


@pytest.fixture
def inventaire(monkeypatch, borne, simuler_commandes):
    def configurer(*, lignes=None, erreur_blocs=None, reponses=(), duree_historique=0,
                   indices=None, attestation=True, executable="/usr/bin/smartctl", mesures=False):
        ordre = []
        trace = simuler_commandes(reponses, executable_present=executable)
        monkeypatch.setattr(stockage_local, "monotonic", lambda: trace.horloge.temps)

        trace.budgets = []

        def etape(nom, valeur):
            def observer(*arguments, budget):
                trace.budgets.append((budget, budget.octets_consommes))
                budget.consommer(1)
                ordre.append(nom)
                if nom == "zpool-status":
                    trace.horloge.temps += duree_historique
                return valeur
            return observer

        donnees = [disque()] if lignes is None and erreur_blocs is None else lignes
        monkeypatch.setattr(stockage_blocs, "_collecter_lsblk", etape("lsblk", (donnees, erreur_blocs)))
        montages = [montage()] if mesures else []
        monkeypatch.setattr(stockage_montages, "_collecter_findmnt", etape("findmnt", (montages, None)))
        monkeypatch.setattr(stockage_montages, "_mesurer_montage", etape("fstatvfs", (compteurs_fs(), None)))
        monkeypatch.setattr(stockage_lvm, "_rapports_lvm", etape("lvm", dict.fromkeys(("pv", "vg", "lv"), ([], None))))
        monkeypatch.setattr(stockage_zfs, "_collecter_sous_verrou", etape("zpool-list", (b"", None)))
        monkeypatch.setattr(stockage_zfs_datasets, "_collecter_sous_verrou", etape("zfs-list", (b"", None)))
        monkeypatch.setattr(stockage_zfs_topologie, "_collecter_sous_verrou",
                            etape("zpool-status", (rapport_topologie(), None)))
        simuler = stockage_processus._executer_processus

        def executer(*arguments, **options):
            budget = options["budget"]
            trace.budgets.append((budget, budget.octets_consommes))
            ordre.append("smartctl")
            return simuler(*arguments, **options)

        borne.indices = _HOTE_PHYSIQUE if indices is None else indices
        lire = borne.acquerir_borne

        def acquerir(operation, chemin, *, limite):
            if operation == "hote":
                ordre.append("hote")
            return lire(operation, chemin, limite=limite)

        borne.acquerir_borne = acquerir

        simulation = SimulationSmart(
            acces_sysfs=borne, lire_indice_hote=borne, executer_processus=executer, autorisee=True,
            attestation_physique=attestation,
        )
        return simulation, trace, ordre

    return configurer


def observer(simulation):
    return stockage_local._etat_stockage_local_simule(smart_demande=True, simulation_smart=simulation)


def index_blocs(resultat):
    return {r["identite"]["identifiant_natif"]: r for r in resultat["sections"]["blocs"]["ressources"] or []}


def couverture(resultat, compteurs, etat, motifs=()):
    assert resultat["couverture_smart"] == {
        **dict(zip(("candidats", "eligibles", "tentatives", "observations_exploitables"), compteurs, strict=True)),
        "couverture": etat, "motifs": sorted(motifs),
    }


def test_racine_unique_par_invocation(inventaire, monkeypatch):
    racines = []
    creer = BudgetStockage.creer

    def enregistrer(**options):
        racine = creer(**options)
        racines.append(racine)
        return racine

    monkeypatch.setattr(BudgetStockage, "creer", staticmethod(enregistrer))
    simulation, trace, ordre = inventaire(mesures=True, reponses=[
        {"document": enveloppe(_VERSION)}, {"document": rapport(temperature={"current": 23})},
    ])
    assert not callable(simulation.lire_indice_hote)
    resultat = observer(simulation)
    couverture(resultat, (1, 1, 1, 1), "complete")
    racine, = racines
    assert racine.capacite == 8 * 1024 * 1024 and racine.echeance == 118
    etapes = ["lsblk", "findmnt", "fstatvfs", "lvm", "zpool-list", "zfs-list", "zpool-status"]
    assert ordre[:7] == etapes and ordre[7] == "hote" and ordre[-2:] == ["smartctl"] * 2
    assert all(b is racine for b, _ in trace.budgets)
    volumes = [n for _, n in trace.budgets]
    assert volumes[:7] == list(range(7))
    assert 7 < volumes[7] < volumes[8] < racine.octets_consommes
    stockage_local.etat_stockage_local()
    assert len(racines) == 2 and racines[1] is not racine
    assert ordre[-7:] == etapes and racines[1].octets_consommes == 7
    assert all(b is racines[1] for b, _ in trace.budgets[9:])


def test_sans_demande_smart_sortie_historique_strictement_identique(inventaire, ata):
    simulation, trace, ordre = inventaire()
    historique = stockage_local.etat_stockage_local()
    resultat = stockage_local._etat_stockage_local_simule(simulation_smart=simulation)
    assert json.dumps(resultat) == json.dumps(historique)
    assert "couverture_smart" not in resultat and "smart" not in index_blocs(resultat)["8:0"]
    assert ordre == ["lsblk", "findmnt", "lvm", "zpool-list", "zfs-list", "zpool-status"] * 2
    assert not trace.recherches and not ata.appels


def test_demande_sans_configuration_autorisee_refusee(inventaire, ata):
    simulation, trace, ordre = inventaire()
    for config in (None, replace(simulation, autorisee=False)):
        with pytest.raises(ValueError, match="Simulation SMART non autorisée"):
            observer(config)
    with pytest.raises(ValueError, match="Dépendances"):
        observer(replace(simulation, lire_indice_hote=lambda *_: None))
    assert not ordre and not trace.recherches and not ata.appels


@pytest.mark.parametrize("attestation,indices", [
    (False, None),
    (True, {**_HOTE_PHYSIQUE, "/proc/cpuinfo": b"processor : 0\nflags : hypervisor\n"}),
    (True, {}),
])
def test_hotes_non_autorises_preservent_les_blocs(inventaire, attestation, indices):
    simulation, trace, ordre = inventaire(attestation=attestation, indices=indices)
    resultat = observer(simulation)
    couverture(resultat, (1, 1, 0, 0), "limitee", {"collecte_empechee"})
    assert not trace.recherches
    assert ordre[:6] == ["lsblk", "findmnt", "lvm", "zpool-list", "zfs-list", "zpool-status"]
    bloc = index_blocs(resultat)["8:0"]
    assert bloc["smart"]["sante_smart"] == {"etat": "indisponible", "valeur": None}
    assert bloc["sante"]["etat"] == bloc["disponibilite"]["etat"] == "non_demande"
    assert "attestation" not in json.dumps(resultat) and "hypervisor" not in json.dumps(resultat)


@pytest.mark.parametrize("lignes,erreur,candidats", [
    (None, "outil_absent", 0), ([disque(), {}], None, 1),
])
def test_inventaire_blocs_incomplet_ne_devient_pas_une_absence_attestee(inventaire, lignes, erreur, candidats):
    simulation, trace, _ = inventaire(lignes=lignes, erreur_blocs=erreur)
    resultat = observer(simulation)
    couverture(resultat, (candidats, 0, 0, 0), "inconnue", {"eligibilite_indeterminee"})
    assert resultat["sections"]["zfs_pools"]["etat"] == resultat["sections"]["lvm_pv"]["etat"] == "connu"
    assert resultat["statut"] == "partielle" and not trace.recherches


@pytest.mark.parametrize("cas", ["aucun", "exclu", "non_demande"])
def test_aucun_eligible_atteste_ne_declenche_pas_de_verification_version(inventaire, ata, cas):
    lignes = [] if cas == "aucun" else [disque(), disque("sda1", "8:1", "part")]
    if cas == "exclu":
        ata.dependants.add((*_DISQUE, "holders"))
    elif cas == "non_demande":
        ata.ajouter_lien((*_DISQUE[:-1], "subsystem"), ("class", "nvme"))
    simulation, trace, ordre = inventaire(lignes=lignes)
    resultat = observer(simulation)
    couverture(resultat, (int(bool(lignes)), 0, 0, 0), "complete")
    assert not trace.recherches and "hote" not in ordre
    assert all("smart" not in bloc for bloc in index_blocs(resultat).values())
    if cas != "aucun":
        code = "smart_bloc_exclu" if cas == "exclu" else "smart_technologie_non_demandee"
        assert any(diagnostic["code"] == code for diagnostic in resultat["diagnostics"])


def test_absence_smartctl_ne_compte_pas_comme_une_tentative_disque(inventaire):
    simulation, trace, _ = inventaire(executable=None)
    resultat = observer(simulation)
    couverture(resultat, (1, 1, 0, 0), "limitee", {"collecte_empechee"})
    assert trace.recherches and trace.appels == []


@pytest.mark.parametrize("duree,eligibles,motifs,diagnostic", [
    (17.85, 1, {"budget"}, "smart_budget"),
    (18.1, 0, {"eligibilite_indeterminee"}, "smart_budget_eligibilite"),
])
def test_budget_global_est_consomme_par_les_collectes_historiques(
    inventaire, ata, duree, eligibles, motifs, diagnostic,
):
    simulation, trace, ordre = inventaire(duree_historique=duree)
    resultat = observer(simulation)
    couverture(resultat, (1, eligibles, 0, 0), "limitee" if eligibles else "inconnue", motifs)
    assert any(item["code"] == diagnostic for item in resultat["diagnostics"])
    assert not trace.recherches and "hote" not in ordre
    assert bool(ata.appels) == bool(eligibles)


def test_identite_modifiee_apres_version_ne_compte_pas_comme_tentative(inventaire, ata):
    def modifier():
        ata.valeurs[_DISKSEQ] = b"44\n"

    simulation, trace, _ = inventaire(reponses=[{"document": enveloppe(_VERSION), "avant_retour": modifier}])
    resultat = observer(simulation)
    couverture(resultat, (1, 1, 0, 0), "limitee", {"collecte_empechee"})
    assert [arguments for _, arguments, _ in trace.appels] == [_VERSION]


def test_nouvelle_commande_refusee_avant_popen_ne_compte_pas_comme_tentative(inventaire):
    simulation, trace, _ = inventaire(reponses=[{"document": enveloppe(_VERSION)}])
    executer = simulation.executer_processus

    def autoriser_version(famille, executables, arguments, echeance, **kwargs):
        if arguments == _ATA:
            return None, None, None, "permissions_insuffisantes"
        return executer(famille, executables, arguments, echeance, **kwargs)

    resultat = observer(replace(simulation, executer_processus=autoriser_version))
    couverture(resultat, (1, 1, 0, 0), "limitee", {"collecte_empechee"})
    assert len(trace.appels) == 1


@pytest.mark.parametrize("nombre", [1, 2, 3])
def test_selection_numerique_et_quota_et_projection(inventaire, ata, trois_identites, monkeypatch, nombre):
    # 8:8 doit passer avant 8:16, contrairement à un tri lexicographique.
    ata.liens["dev", "block", "8:8"] = ata.liens["dev", "block", "8:0"]
    ata.valeurs[(*_DISQUE, "dev")] = b"8:8\n"
    noeud = ata.noeud_bloc

    def lire_noeud(kname):
        infos = noeud(kname)
        if kname == "sda":
            infos.st_rdev = makedev(8, 8)
        return infos

    monkeypatch.setattr(ata, "noeud_bloc", lire_noeud)
    lignes = [disque("sda", "8:8"), disque("sdb", "8:16"), disque("sdc", "8:32")][:nombre]
    commandes_disques = [(*_ATA[:-1], f"/dev/{ligne['kname']}") for ligne in lignes[:2]]
    reponses = [{"document": enveloppe(_VERSION)}] + [
        {"document": rapport(arguments=commande, temperature={"current": 23 + position})}
        for position, commande in enumerate(commandes_disques)
    ]
    simulation, trace, ordre = inventaire(lignes=list(reversed(lignes)), reponses=reponses)
    resultat = observer(simulation)
    mesures = min(nombre, 2)
    couverture(resultat, (nombre, nombre, mesures, mesures),
               "limitee" if nombre > mesures else "complete", {"quota"} if nombre > mesures else set())
    assert ordre.count("lsblk") == 1
    assert ordre[:6] == ["lsblk", "findmnt", "lvm", "zpool-list", "zfs-list", "zpool-status"]
    assert [arguments for _, arguments, _ in trace.appels] == [_VERSION, *commandes_disques]
    blocs = index_blocs(resultat)
    assert blocs["8:8"]["smart"]["temperature_celsius"]["valeur"] == 23
    if nombre >= 2:
        assert blocs["8:16"]["smart"]["temperature_celsius"]["valeur"] == 24
    if nombre == 3:
        assert "smart" not in blocs["8:32"]


def test_veille_tentative_sans_observation(inventaire):
    document = rapport(3, power_mode={"ata_value": 0, "name": "STANDBY"})
    simulation, _, _ = inventaire(reponses=[{"document": enveloppe(_VERSION)}, {"document": document, "retour": 3}])
    resultat = observer(simulation)
    couverture(resultat, (1, 1, 1, 0), "limitee", {"collecte_empechee"})
    assert index_blocs(resultat)["8:0"]["smart"]["sante_smart"] == {"etat": "indisponible", "valeur": None}


@pytest.mark.parametrize("seuils,verdict_attendu", [(None, None), ([], None), ([
    {"id": 17, "value": 44, "thresh": 16, "worst": 35, "when_failed": ""},
], "sain")])
def test_mesure_exploitable_sante_et_provenance(inventaire, seuils, verdict_attendu):
    champs = {
        "smart_status": {"passed": True}, "temperature": {"current": -17}, "power_cycle_count": 0,
        "serial_number": "MARQUEUR_PRIVE", "wwn": {"id": "MARQUEUR_PRIVE"}, "diskseq": "MARQUEUR_PRIVE",
    }
    if seuils is not None:
        champs["ata_smart_attributes"] = {"table": seuils}
    document = rapport(**champs)
    simulation, _, _ = inventaire(reponses=[{"document": enveloppe(_VERSION)}, {"document": document}])
    resultat = observer(simulation)
    couverture(resultat, (1, 1, 1, 1), "complete")
    assert not [d for d in resultat["diagnostics"] if d["code"].startswith("smart_")]
    observe = index_blocs(resultat)["8:0"]
    smart = observe["smart"]
    assert smart["sante_smart"]["valeur"] == verdict_attendu
    assert smart["disponibilite_smart"]["valeur"] == "accessible"
    assert smart["temperature_celsius"]["valeur"] == -17
    assert smart["cycles_alimentation"]["valeur"] == "0"
    assert smart["heures_fonctionnement"] == {"etat": "inconnu", "valeur": None}
    assert observe["sante"]["etat"] == observe["disponibilite"]["etat"] == "non_demande"
    assert smart["temperature_celsius"]["provenance"]["perimetre_mesure"]["ressource"] == observe["identite"]
    assert smart["temperature_celsius"]["provenance"]["observation"] == smart["cycles_alimentation"]["provenance"]["observation"]
    texte = json.dumps(resultat)
    assert all(terme not in texte for terme in ("MARQUEUR_PRIVE", "/dev/", "diskseq", "argv", "ata_smart_attributes"))


def test_budget_epuise_apres_demarrage_conserve_la_tentative(inventaire):
    trace = None

    def epuiser():
        trace.horloge.temps += 4

    simulation, trace, _ = inventaire(reponses=[
        {"document": enveloppe(_VERSION)},
        {"document": rapport(temperature={"current": 23}), "avant_retour": epuiser},
    ])
    resultat = observer(simulation)
    couverture(resultat, (1, 1, 1, 0), "limitee", {"collecte_empechee"})
    assert any(diagnostic["code"] == "smart_budget_collecte" for diagnostic in resultat["diagnostics"])
    assert index_blocs(resultat)["8:0"]["smart"]["temperature_celsius"]["valeur"] is None


def test_mauvaise_provenance_rejetee_par_le_contrat_public(inventaire, monkeypatch):
    sim, _, _ = inventaire(reponses=[
        {"document": enveloppe(_VERSION)}, {"document": rapport(power_cycle_count=1)},
    ])
    normaliser = stockage_smart_assemblage.normaliser_smart_ata

    def incoherent(*args, **kwargs):
        sortie = normaliser(*args, **kwargs)
        perimetre = sortie.smart["cycles_alimentation"]["provenance"]["perimetre_mesure"]
        perimetre["ressource"]["identifiant_natif"] = "8:16"
        return sortie

    monkeypatch.setattr(stockage_smart_assemblage, "normaliser_smart_ata", incoherent)
    with pytest.raises(ValueError, match="Périmètre de mesure SMART incohérent"):
        observer(sim)


def test_inventaires_successifs_sans_fuite_de_resultats(inventaire):
    simulation, trace, ordre = inventaire(reponses=[
        {"document": enveloppe(_VERSION)}, {"document": rapport(power_cycle_count=42)},
        {"document": enveloppe(_VERSION)}, {"document": rapport(temperature={"current": 19})},
    ])
    premier = observer(simulation)
    second = observer(simulation)
    assert index_blocs(premier)["8:0"]["smart"]["cycles_alimentation"]["valeur"] == "42"
    assert index_blocs(second)["8:0"]["smart"]["cycles_alimentation"]["etat"] == "inconnu"
    assert index_blocs(second)["8:0"]["smart"]["temperature_celsius"]["valeur"] == 19
    assert ordre.count("lsblk") == 2 and len(trace.appels) == 4
    historique = stockage_local.etat_stockage_local()
    assert ordre.count("lsblk") == 3 and len(trace.appels) == 4
    assert "couverture_smart" not in historique and "smart" not in index_blocs(historique)["8:0"]


@pytest.mark.parametrize("temperature", [23, None])
def test_contradiction_de_normalisation_cible_le_bon_bloc(inventaire, trois_identites, temperature):
    arguments = (*_ATA[:-1], "/dev/sdb")
    document = rapport(
        arguments=arguments, smart_status={"passed": True}, temperature={"current": temperature},
        ata_smart_attributes={"table": [
            {"id": 17, "value": 10, "thresh": 20, "worst": 10, "when_failed": "now", "flags": {"prefailure": False}},
        ]},
    )
    assert interpreter_rapport(json_octets(document), 0, arguments).code == CodeSmart.RAPPORT_PARTIEL
    simulation, _, _ = inventaire(lignes=[disque(), disque("sdb", "8:16")], reponses=[
        {"document": enveloppe(_VERSION)}, {"document": rapport(power_cycle_count=7)}, {"document": document},
    ])
    resultat = observer(simulation)
    if temperature is None:
        couverture(resultat, (2, 2, 2, 1), "limitee", {"collecte_empechee"})
    else:
        couverture(resultat, (2, 2, 2, 2), "complete")
    blocs = index_blocs(resultat)
    assert blocs["8:0"]["smart"]["cycles_alimentation"]["valeur"] == "7"
    bloc = blocs["8:16"]
    assert bloc["smart"]["temperature_celsius"]["valeur"] == temperature
    assert bloc["smart"]["sante_smart"]["etat"] == "inconnu"
    assert bloc["sante"]["etat"] == bloc["disponibilite"]["etat"] == "non_demande"
    assert resultat["statut"] == "partielle"
    assert [d["ressource"] for d in resultat["diagnostics"] if d["code"] == "smart_rapport_contradictoire"] == [
        bloc["identite"],
    ]


@pytest.mark.parametrize("retour,code", [(0, "smart_origine_verdict_indeterminee"), (4, "smart_commande_ou_somme_controle")])
def test_diagnostic_de_normalisation_distinct_de_la_couverture(inventaire, retour, code):
    document = rapport(retour, smart_status={"passed": True}, temperature={"current": 23})
    if retour == 0:
        document["smartctl"]["messages"] = [{"string": "MARQUEUR_PRIVE"}]
    simulation, _, _ = inventaire(reponses=[
        {"document": enveloppe(_VERSION)}, {"document": document, "retour": retour},
    ])
    resultat = observer(simulation)
    bloc = index_blocs(resultat)["8:0"]
    if retour == 0:
        couverture(resultat, (1, 1, 1, 1), "complete")
        assert bloc["smart"]["temperature_celsius"]["valeur"] == 23
    else:
        couverture(resultat, (1, 1, 1, 0), "limitee", {"collecte_empechee"})
        assert bloc["smart"]["temperature_celsius"]["etat"] == "indisponible"
    assert bloc["smart"]["sante_smart"]["valeur"] is None
    assert resultat["statut"] == "partielle"
    assert [d for d in resultat["diagnostics"] if "ressource" in d and d["code"].startswith("smart_")] == [
        {"code": code, "section": "blocs", "niveau": "limitation", "ressource": bloc["identite"]},
    ]
    assert "MARQUEUR_PRIVE" not in json.dumps(resultat)


@pytest.fixture
def lot(borne, trois_identites, simuler_commandes):
    observations = [i.bloc for i in trois_identites[:2]]
    blocs = {b.maj_min: {"identite": _identite_locale("bloc", b.maj_min)} for b in observations}
    documents = [enveloppe(_VERSION), rapport(temperature={"current": 23}),
                 rapport(arguments=(*_ATA[:-1], "/dev/sdb"), temperature={"current": 24})]
    trace = simuler_commandes([{"document": d, "duree": t} for d, t in zip(documents, (1, 1.5, 0))])
    racine = BudgetStockage.creer(horloge=lambda: trace.horloge.temps)
    racine.consommer(17)

    def lancer(executer=stockage_processus._executer_processus):
        return stockage_smart_assemblage.assembler_smart(
            {"etat": "connu", "couverture": "complete"}, blocs, observations,
            SimulationSmart(borne, borne, executer, True, True), budget=racine,
        )

    trace.volume = 17 + sum(len(json_octets(d)) for d in documents)
    return lancer, racine, trace


def test_budget_unique_du_premier_attribut_au_dernier_disque(lot, borne, monkeypatch):
    lancer, racine, trace = lot
    budgets = []
    verifier = BudgetSmart.verifier_acquisition

    def observer(self):
        budgets.append(self)
        return verifier(self)

    monkeypatch.setattr(BudgetSmart, "verifier_acquisition", observer)
    bilan, _ = lancer()
    assert bilan["observations_exploitables"] == bilan["tentatives"] == 2
    assert bilan["couverture"] == "complete"
    assert budgets[0].racine is racine and all(b is budgets[0] for b in budgets)
    assert racine.octets_consommes == trace.volume + sum(n for *_, n in borne.lectures)
    assert trace.echeances == [(100, 102), (101, 103), (102.5, 103.6)]


@pytest.mark.parametrize("temps", [False, True])
def test_racine_epuisee_avant_eligibilite(lot, borne, temps):
    lancer, racine, trace = lot
    if temps:
        trace.horloge.temps = racine.echeance
    else:
        racine.consommer(racine.octets_restants)
    bilan, diagnostics = lancer()
    assert bilan["couverture"] == "inconnue" and not borne.lectures and not trace.recherches
    assert diagnostics[0]["code"] == ("budget_global_temps_epuise" if temps else "budget_global_volume_epuise")


@pytest.mark.parametrize("code", ["budget_global_temps_epuise", "budget_global_volume_epuise",
                                  "reserve_nettoyage_insuffisante", "processus_residuel", "format_non_supporte"])
def test_cause_commune_conservee(lot, code):
    lancer, racine, trace = lot

    def refuser(*args, budget):
        assert budget is racine
        return None, None, None, code

    bilan, diagnostics = lancer(refuser)
    assert diagnostics[0] == {"section": "blocs", "code": code}
    assert bilan["tentatives"] == 0 and not trace.appels
    assert bilan["motifs"] == (["budget"] if "epuise" in code or "reserve" in code else ["collecte_empechee"])


@pytest.mark.parametrize("incident", ["volume", "violation", "fournisseur"])
@pytest.mark.parametrize("disque", [1, 2])
def test_identite_finale_interrompue(lot, borne, incident, disque):
    lancer, racine, trace = lot
    lire = borne.acquerir_borne
    reprises = []

    def surveiller(*args, **kwargs):
        if len(trace.appels) == disque + 1:
            reprises.append(True)
            raise OSError("confidentiel")
        return lire(*args, **kwargs)

    borne.acquerir_borne = surveiller

    def executer(*args, **kwargs):
        sortie = stockage_processus._executer_processus(*args, **kwargs)
        if len(trace.appels) == disque + 1:
            if incident == "volume":
                racine.consommer(racine.octets_restants)
            elif incident == "violation":
                racine.signaler_violation(volume_inconnu=True)
        return sortie

    bilan, diagnostics = lancer(executer)
    assert bilan["tentatives"] == disque and bilan["observations_exploitables"] == disque - 1
    assert bilan["couverture"] == "limitee" and "collecte_empechee" in bilan["motifs"]
    assert len(reprises) == int(incident == "fournisseur")
    assert all(p.stdout.ferme and p.stderr.ferme for p in trace.processus)
    assert racine.compteur_fiable == (incident == "volume")
    cause = "budget_global_volume_epuise" if incident == "volume" else "violation_fournisseur_smart"
    cible = "8:0" if disque == 1 else "8:16"
    assert any(d["code"] == cause and d["ressource"]["identifiant_natif"] == cible for d in diagnostics)


@pytest.mark.parametrize("lance", [False, True])
def test_verification_finale_selon_lancement(lot, borne, lance):
    lancer, _, _ = lot
    avant = []

    def executer(*args, **options):
        if "au_lancement" not in options:
            return stockage_processus._executer_processus(*args, **options)
        if lance:
            options["au_lancement"]()
        avant.append(len(borne.lectures))
        return None, None, None, "budget_global_temps_epuise"

    bilan, diagnostics = lancer(executer)
    assert bilan["tentatives"] == int(lance) and not bilan["observations_exploitables"]
    assert (len(borne.lectures) > avant[0]) is lance
    assert diagnostics[0]["code"] == "budget_global_temps_epuise"


@pytest.mark.parametrize("disque,exception", [
    (None, RuntimeError), (1, RuntimeError), (2, RuntimeError), (1, KeyboardInterrupt),
])
def test_exception_apres_lancement_et_identite_finale(lot, borne, disque, exception):
    from labpilot.stockage.stockage_budget import AcquisitionInterdite

    lancer, racine, trace = lot
    initiale = exception("lanceur")
    avant = []

    def refuser(*args, **options):
        raise OSError

    def executer(*args, **options):
        sortie = stockage_processus._executer_processus(*args, **options)
        if "au_lancement" in options and len(trace.appels) == (disque or 1) + 1:
            avant.append(len(borne.lectures))
            if disque:
                borne.acquerir_borne = refuser
            raise initiale
        return sortie

    if disque and exception is RuntimeError:
        bilan, diagnostics = lancer(executer)
        assert bilan["tentatives"] == disque and bilan["observations_exploitables"] == disque - 1
        assert bilan["couverture"] == "limitee" and len(trace.appels) == disque + 1
        assert [d["code"] for d in diagnostics] == ["echec_commande", "violation_fournisseur_smart"]
        cible = "8:0" if disque == 1 else "8:16"
        assert all(d["ressource"]["identifiant_natif"] == cible for d in diagnostics)
    else:
        with pytest.raises(exception) as erreur:
            lancer(executer)
        assert erreur.value is initiale
    assert all(p.stdout.ferme and p.stderr.ferme for p in trace.processus)
    if disque:
        with pytest.raises(AcquisitionInterdite):
            racine.verifier()
        assert not racine.compteur_fiable
    else:
        assert len(borne.lectures) > avant[0]


def test_violation_finale_conserve_erreur_du_lanceur(lot, borne):
    lancer, racine, trace = lot

    def refuser(*args, **options):
        raise OSError

    def executer(*args, **options):
        sortie = stockage_processus._executer_processus(*args, **options)
        if "au_lancement" in options:
            borne.acquerir_borne = refuser
            return None, None, None, "delai_depasse"
        return sortie

    bilan, diagnostics = lancer(executer)
    assert bilan["tentatives"] == 1 and not bilan["observations_exploitables"]
    assert len(trace.appels) == 2 and not racine.compteur_fiable
    assert [d["code"] for d in diagnostics] == ["delai_depasse", "violation_fournisseur_smart"]


def test_collision_diagnostic_smart():
    profil = stockage_local._PROFIL_LOCAL
    conflit = {"processus_smart_residuel": profil.diagnostics["echec_commande"]}
    with pytest.raises(ValueError, match="Définitions contradictoires"):
        stockage_local.profil_avec_smart(replace(profil, diagnostics=conflit))


def test_solde_nul_apres_derniere_acquisition(inventaire, monkeypatch):
    inventaire()
    lire = stockage_zfs_topologie._collecter_sous_verrou

    def terminer(*, budget):
        rapport = lire(budget=budget)
        budget.consommer(budget.octets_restants)
        return rapport

    monkeypatch.setattr(stockage_zfs_topologie, "_collecter_sous_verrou", terminer)
    assert stockage_local.etat_stockage_local()["statut"] == "complete"


def test_residuel_smart_avant_lanceur(inventaire, monkeypatch):
    simulation, trace, _ = inventaire()
    disponible = stockage_processus._famille_disponible
    monkeypatch.setattr(stockage_processus, "_famille_disponible", lambda f: f != "smart" and disponible(f))
    resultat = observer(simulation)
    assert not trace.recherches and resultat["statut"] == "partielle"
    assert {"section": "blocs", "code": "processus_smart_residuel", "niveau": "limitation"} in resultat["diagnostics"]


def test_cause_globale_smart_sans_cible_arbitraire(inventaire):
    simulation, _, _ = inventaire(reponses=[{"document": enveloppe(_VERSION)}])

    def refuser(*args, **options):
        if "au_lancement" in options:
            return None, None, None, "budget_global_volume_epuise"
        return simulation.executer_processus(*args, **options)

    resultat = observer(replace(simulation, executer_processus=refuser))
    assert resultat["statut"] == "partielle"
    diagnostics = resultat["diagnostics"]
    assert {"section": "blocs", "code": "budget_global_volume_epuise", "niveau": "erreur"} in diagnostics
    assert sum(d["code"] == "smart_budget" for d in diagnostics) == 1


def test_violation_et_cause_initiale_publiques(inventaire):
    simulation, _, _ = inventaire(reponses=[{"document": enveloppe(_VERSION)}, {"document": rapport()}])

    def executer(*args, **options):
        sortie = simulation.executer_processus(*args, **options)
        if "au_lancement" in options:
            options["budget"].signaler_violation(volume_inconnu=True)
            raise RuntimeError("interne")
        return sortie

    resultat = observer(replace(simulation, executer_processus=executer))
    diagnostics = resultat["diagnostics"]
    assert {"section": "blocs", "code": "echec_commande", "niveau": "erreur"} in diagnostics
    assert {"section": "blocs", "code": "violation_fournisseur_smart", "niveau": "erreur",
            "ressource": index_blocs(resultat)["8:0"]["identite"]} in diagnostics
    assert "interne" not in repr(diagnostics)


@pytest.mark.parametrize("vide", [False, True])
def test_interdiction_entre_familles(inventaire, monkeypatch, borne, vide):
    simulation, trace, ordre = inventaire(lignes=[] if vide else [disque()])
    lire = stockage_montages._inventaire_montages

    def terminer(blocs, *, budget):
        rapport = lire(blocs, budget=budget)
        budget.signaler_violation(volume_inconnu=False)
        return rapport

    monkeypatch.setattr(stockage_montages, "_inventaire_montages", terminer)
    resultat = observer(simulation)
    assert ordre == ["lsblk", "findmnt"] and not borne.appels and not trace.recherches
    assert resultat["sections"]["montages"]["ressources"] == []
    assert resultat["sections"]["lvm_pv"]["etat"] == "indisponible"
    codes = {"acquisition_interdite", "couverture_non_etablie"}
    if vide:
        couverture(resultat, (0, 0, 0, 0), "complete")
    else:
        couverture(resultat, (1, 0, 0, 0), "inconnue", {"eligibilite_indeterminee"})
        codes.add("smart_eligibilite_indeterminee")
    assert {d["code"] for d in resultat["diagnostics"]} == codes


def test_interruption_zfs_conserve_pool(inventaire, monkeypatch):
    from tests.stockage.zfs.test_stockage_zfs_assemblage import ligne_pool
    from labpilot.stockage.stockage_budget import AcquisitionInterdite

    simulation, trace, ordre = inventaire()
    monkeypatch.setattr(stockage_zfs, "_collecter_sous_verrou", lambda *, budget: (ligne_pool(), None))

    def interrompre(*, budget):
        raise AcquisitionInterdite("confidentiel")

    monkeypatch.setattr(stockage_zfs_datasets, "_collecter_sous_verrou", interrompre)
    resultat = observer(simulation)
    assert resultat["sections"]["zfs_pools"]["ressources"]
    assert resultat["sections"]["zfs_datasets"]["ressources"] is None
    assert resultat["sections"]["zfs_vdevs"]["ressources"] is None
    assert "zpool-status" not in ordre and not trace.recherches and "confidentiel" not in repr(resultat)
    assert not stockage_processus._VERROU_ZFS.locked()


def test_violation_smart_conserve_premier_disque(inventaire, trois_identites, borne):
    simulation, trace, _ = inventaire(lignes=[disque(), disque("sdb", "8:16")], reponses=[
        {"document": enveloppe(_VERSION)}, {"document": rapport(temperature={"current": 23})},
        {"document": rapport(arguments=(*_ATA[:-1], "/dev/sdb"))},
    ])
    lire = borne.acquerir_borne

    def interrompre(*args, **options):
        if len(trace.appels) == 3:
            raise OSError("confidentiel")
        return lire(*args, **options)

    borne.acquerir_borne = interrompre
    resultat = observer(simulation)
    couverture(resultat, (2, 2, 2, 1), "limitee", {"collecte_empechee"})
    assert index_blocs(resultat)["8:0"]["smart"]["temperature_celsius"]["valeur"] == 23
    assert resultat["statut"] == "partielle" and "confidentiel" not in repr(resultat)
    assert any(d["code"] == "violation_fournisseur_smart" for d in resultat["diagnostics"])
    assert not any(d["code"] == "acquisition_interdite" for d in resultat["diagnostics"])
    assert all(p.stdout.ferme and p.stderr.ferme for p in trace.processus)


@pytest.mark.parametrize("module,fonction,noms", [
    (stockage_blocs, "_collecter_lsblk", ("blocs",)),
    (stockage_montages, "_collecter_findmnt", ("montages", "systemes_fichiers")),
    (stockage_zfs_topologie, "_collecter_sous_verrou", ("zfs_vdevs",)),
])
@pytest.mark.parametrize("inconnu", [False, True])
def test_retour_invalide_avant_projection(inventaire, monkeypatch, module, fonction, noms, inconnu):
    _, _, ordre = inventaire(mesures=True)
    lire = getattr(module, fonction)

    def invalider(*, budget):
        rapport = lire(budget=budget)
        budget.signaler_violation(volume_inconnu=inconnu)
        return rapport

    monkeypatch.setattr(module, fonction, invalider)
    resultat = stockage_local.etat_stockage_local()
    sections = resultat["sections"]
    for nom in noms:
        assert sections[nom]["etat"] == "indisponible" and sections[nom]["ressources"] is None
        assert sections[nom]["couverture"] == "inconnue"
        assert sum(d["section"] == nom and d["code"] == "acquisition_interdite"
                   for d in resultat["diagnostics"]) == 1
    assert resultat["statut"] == ("indisponible" if module is stockage_blocs else "partielle")
    if module is stockage_zfs_topologie:
        assert sections["zfs_pools"]["ressources"] == sections["zfs_datasets"]["ressources"] == []
    else:
        assert "fstatvfs" not in ordre


@pytest.mark.parametrize("smart", [False, True])
def test_interdiction_apres_derniere_famille_validee(inventaire, monkeypatch, smart):
    simulation, _, _ = inventaire(reponses=[
        {"document": enveloppe(_VERSION)}, {"document": rapport(temperature={"current": 23})},
    ])
    module = stockage_local if smart else stockage_local.stockage_zfs_assemblage
    nom = "assembler_smart" if smart else "_inventaire_zfs"
    collecter = getattr(module, nom)

    def terminer(*args, budget):
        resultat = collecter(*args, budget=budget)
        budget.signaler_violation(volume_inconnu=True)
        return resultat

    monkeypatch.setattr(module, nom, terminer)
    resultat = observer(simulation) if smart else stockage_local.etat_stockage_local()
    assert resultat["statut"] == "partielle"
    assert resultat["sections"]["zfs_vdevs"]["etat"] == "connu"
    assert [d for d in resultat["diagnostics"] if d["code"] == "acquisition_interdite"] == [
        {"section": "blocs" if smart else "zfs_vdevs", "code": "acquisition_interdite", "niveau": "erreur"},
    ]
    if smart:
        couverture(resultat, (1, 1, 1, 1), "complete")
        assert index_blocs(resultat)["8:0"]["smart"]["temperature_celsius"]["valeur"] == 23


def test_expiration_apres_derniere_acquisition(inventaire):
    inventaire(duree_historique=19)
    assert stockage_local.etat_stockage_local()["statut"] == "complete"
