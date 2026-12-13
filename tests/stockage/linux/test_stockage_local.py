import hashlib
import json
from types import SimpleNamespace

import pytest

from labpilot.stockage.linux import stockage_blocs, stockage_local, stockage_lvm, stockage_montages
from labpilot.stockage.stockage_budget import AcquisitionInterdite, BudgetStockage
from labpilot.stockage.stockage_contrats import ProfilRessource, RegleDiagnostic, RegleSection


pytestmark = pytest.mark.usefixtures("interdire_commandes_stockage")


def test_findmnt_indisponible_conserve_les_blocs(simuler_montages_stockage, donnees_stockage):
    resultat = simuler_montages_stockage(None, diagnostic="outil_absent")
    assert resultat["statut"] == "partielle" and set(donnees_stockage.ressources(resultat)) == {"8:0"}
    assert resultat["sections"]["montages"]["etat"] == "indisponible"
    assert resultat["sections"]["systemes_fichiers"]["etat"] == "indisponible"


@pytest.mark.parametrize("instant,code", [
    (18.0, "budget_global_temps_epuise"),
    (17.9, "reserve_nettoyage_insuffisante"),
    (0.0, "budget_global_volume_epuise"),
])
def test_budget_commun_apres_les_blocs(monkeypatch, donnees_stockage, instant, code):
    maintenant = 0.0
    monkeypatch.setattr(stockage_local, "monotonic", lambda: maintenant)
    monkeypatch.setattr(stockage_blocs, "_collecter_lsblk", lambda *, budget: ([donnees_stockage.bloc()], None))
    inventaire = stockage_blocs._inventaire_blocs

    def collecter(*, budget):
        nonlocal maintenant
        resultat = inventaire(budget=budget)
        maintenant = instant
        if code == "budget_global_volume_epuise":
            budget.consommer(budget.octets_restants)
        return resultat

    monkeypatch.setattr(stockage_blocs, "_inventaire_blocs", collecter)
    resultat = stockage_local.etat_stockage_local()
    assert resultat["statut"] == "partielle"
    assert set(donnees_stockage.ressources(resultat)) == {"8:0"}
    assert "couverture_smart" not in resultat
    restantes = {"montages", "systemes_fichiers", "lvm_pv", "lvm_vg", "lvm_lv",
                 "zfs_pools", "zfs_datasets", "zfs_vdevs"}
    assert all(resultat["sections"][nom]["etat"] == "indisponible" for nom in restantes)
    causes = [d for d in resultat["diagnostics"] if d["code"] == code]
    assert sorted(causes, key=lambda d: d["section"]) == [
        {"section": nom, "code": code, "niveau": "erreur"} for nom in sorted(restantes)
    ]


# Empreintes du JSON public avant découpage, ordre des champs inclus.
@pytest.mark.parametrize("etat,empreinte_blocs,empreinte_stockage", [
    ("complete", "bff144f78c184342621d7dc8f72f0c0ff6e5cfdfc51952d822bb54059ca0da31",
     "4ca8f474bff8731dfd156dd898a833b01669a1a3d23a013636d3c96df078a70b"),
    ("partielle", "f8d2783d815b98d4b17e089f557f9936cd3d2f22982a06193487f0843bbb3590",
     "8936af22767288d4f0db2b0804c30c4e50ef7e5fba3b68b4d0d63da75c3db80e"),
    ("indisponible", "405c3f342d23bea433e8975b1ad9f27035815dbe1b53c34acb96f823774ea2bd",
     "bbc100eef08f3d34b278356c9c3721d196506a16b69744480f7a42b74f766a59"),
])
def test_sorties_publiques_identiques_a_la_reference(
    monkeypatch, simuler_rapports_zfs, etat, empreinte_blocs, empreinte_stockage,
):
    def uuid(numero):
        return f"A{numero:05d}-bcDE-Fghi-JKLm-nOpQ-rSTu-V01234"

    disque = {"name": "sda", "kname": "sda", "type": "disk", "size": "9007199254740993", "rm": False,
              "ro": False, "maj:min": "8:0"}
    montage = {"id": 42, "parent": 42, "source": "/dev/sda", "target": "/", "fstype": "ext4",
               "fsroot": "/", "maj:min": "8:0"}
    blocs = ([disque], None)
    montages = ([montage], None)
    rapports = {
        "pv": ([dict(pv_uuid=uuid(1), pv_name="/dev/sda", pv_size="1000", pv_free="500", pv_major="8",
                     pv_minor="0", vg_uuid=uuid(10), vg_name="groupe")], None),
        "vg": ([dict(vg_uuid=uuid(10), vg_name="groupe", vg_size="1000", vg_free="500")], None),
        "lv": ([dict(lv_uuid=uuid(20), lv_name="volume", vg_uuid=uuid(10), vg_name="groupe",
                     lv_size="500", lv_attr="-wi-a-----", segtype="linear")], None),
    }
    compteurs = dict(f_blocks=100, f_frsize=4096, f_bfree=70, f_bavail=60, f_files=1000, f_ffree=800, f_favail=700)
    if etat == "partielle":
        blocs = ([disque, {}], None)
        montages = ([montage], "avertissement_findmnt")
        rapports["vg"] = (None, "permissions_insuffisantes")
    elif etat == "indisponible":
        blocs, montages = (None, "outil_absent"), (None, "delai_depasse")
        rapports = dict.fromkeys(rapports, (None, "outil_absent"))
    appels = []

    def simuler(nom, valeur):
        def repondre(*_, budget=None):
            assert (budget is None) == (not appels)
            appels.append(nom)
            return valeur

        return repondre

    monkeypatch.setattr(stockage_blocs, "_collecter_lsblk", simuler("lsblk", blocs))
    monkeypatch.setattr(stockage_montages, "_collecter_findmnt", simuler("findmnt", montages))
    monkeypatch.setattr(stockage_montages, "_mesurer_montage", simuler("fstatvfs", (compteurs, None)))
    monkeypatch.setattr(stockage_lvm, "_rapports_lvm", simuler("lvm", rapports))
    appels_zfs, _ = simuler_rapports_zfs() if etat != "indisponible" else simuler_rapports_zfs(("absent",) * 3)
    resultat_blocs = stockage_local.etat_blocs_locaux()
    assert appels_zfs == []
    resultat_stockage = stockage_local.etat_stockage_local()
    assert len(appels_zfs) == 3
    assert resultat_stockage["statut"] == etat
    sections_zfs = {"zfs_pools", "zfs_datasets", "zfs_vdevs"}
    assert sections_zfs <= resultat_stockage["sections"].keys()
    projection_linux = {
        **resultat_stockage,
        "sections": {nom: section for nom, section in resultat_stockage["sections"].items() if nom not in sections_zfs},
        "diagnostics": [d for d in resultat_stockage["diagnostics"] if d["section"] not in sections_zfs],
    }
    for resultat, empreinte in ((resultat_blocs, empreinte_blocs), (projection_linux, empreinte_stockage)):
        assert resultat["statut"] == etat
        sortie = json.dumps(resultat, ensure_ascii=False, allow_nan=False).encode()
        assert hashlib.sha256(sortie).hexdigest() == empreinte
    mesures = ["fstatvfs"] if etat == "complete" else []
    assert appels == ["lsblk", "lsblk", "findmnt", *mesures, "lvm"]


@pytest.mark.parametrize("attribut,definition", [
    ("_SECTIONS", {"blocs": RegleSection({"autre"}, {"lsblk"})}),
    ("_RESSOURCES", {"bloc": ProfilRessource(stockage_blocs._BLOC.identifiant, {})}),
    ("_DIAGNOSTICS", {"outil_absent": RegleDiagnostic("information", False)}),
    ("_DIAGNOSTICS", {"couverture_limitee": RegleDiagnostic("information", False)}),
    ("_DEMANDE", {"blocs": frozenset()}),
])
def test_composition_refuse_les_collisions(attribut, definition):
    contribution = dict(_SECTIONS={}, _RESSOURCES={}, _DIAGNOSTICS={}, _DEMANDE={}, _METHODES=set(), _PORTEES=set())
    contribution[attribut] = definition
    with pytest.raises(ValueError, match="Définitions contradictoires"):
        stockage_local._composer_profil(stockage_blocs, SimpleNamespace(**contribution))


def test_traduction_par_famille_et_section():
    temps = "budget_global_temps_epuise"
    volume = "budget_global_volume_epuise"
    causes = [
        {"section": section, "code": code} for section, code in (
            ("lvm_vg", "processus_residuel"), ("zfs_vdevs", "processus_residuel"),
            ("lvm_pv", temps), ("lvm_pv", volume), ("lvm_pv", temps), ("zfs_pools", temps),
        )
    ]
    assert stockage_local._diagnostics_publics({}, causes) == [
        {"section": "lvm_vg", "code": "processus_lvm_residuel"},
        {"section": "zfs_vdevs", "code": "processus_zfs_residuel"},
        {"section": "lvm_pv", "code": temps}, {"section": "lvm_pv", "code": volume},
        {"section": "zfs_pools", "code": temps},
    ]


@pytest.mark.parametrize("code", [
    "budget_global_volume_epuise", "reserve_nettoyage_insuffisante", "mesure_reserve_insuffisante",
])
def test_mesures_conservent_les_cibles(simuler_montages_stockage, donnees_stockage, code):
    from tests.stockage.linux.test_stockage_montages import montage

    resultat = simuler_montages_stockage(
        [montage(), montage(43, appareil="8:16", cible="/data", source="/dev/sdb")],
        blocs=[donnees_stockage.bloc(), donnees_stockage.bloc("sdb", "8:16")],
        sonde=lambda *_, budget: (None, code),
    )
    assert resultat["statut"] == "partielle"
    assert resultat["sections"]["systemes_fichiers"]["couverture"] == "complete"
    diagnostics = resultat["diagnostics"]
    cibles = [d["ressource"] for d in diagnostics if d["code"] == "mesure_budget_epuise"]
    assert len(cibles) == 2 and cibles[0] != cibles[1]
    globaux = [d for d in diagnostics if d["code"] == code]
    if code == "mesure_reserve_insuffisante":
        assert not globaux
    else:
        assert globaux == [{"section": "systemes_fichiers", "code": code, "niveau": "erreur"}]


def test_code_inconnu_reste_refuse(simuler_montages_stockage):
    with pytest.raises(ValueError, match="Code de stockage invalide"):
        simuler_montages_stockage(None, diagnostic="budget_inconnu")


def test_causes_simultanees_sur_la_meme_mesure():
    cible = {"section": "systemes_fichiers", "ressource": {"identifiant_natif": "8:0"}}
    causes = ["budget_global_temps_epuise", "budget_global_volume_epuise"]
    resultat = stockage_local._diagnostics_publics({}, [{**cible, "code": code} for code in causes])
    assert [d["code"] for d in resultat if "ressource" not in d] == causes
    assert [d for d in resultat if "ressource" in d] == [{**cible, "code": "mesure_budget_epuise"}]


def test_cible_smart_invalide_non_effacee():
    diagnostic = {"section": "blocs", "code": "budget_epuise", "ressource": {"identifiant_natif": "8:0"}}
    with pytest.raises(ValueError, match="Cible SMART invalide"):
        stockage_local._diagnostics_publics({"blocs": {"ressources": []}}, [], [diagnostic])


@pytest.mark.parametrize("code", ["outil_absent", "echec_commande"])
def test_doublon_historique_refuse_par_le_contrat(monkeypatch, simuler_montages_stockage, code):
    inventaire = stockage_blocs._inventaire_blocs

    def doubler(*, budget):
        sections, diagnostics = inventaire(budget=budget)
        return sections, diagnostics + [{"section": "blocs", "code": code}] * 2

    monkeypatch.setattr(stockage_blocs, "_inventaire_blocs", doubler)
    with pytest.raises(ValueError, match="Diagnostic de stockage dupliqué"):
        simuler_montages_stockage([])


def test_collisions_smart_limitees_aux_origines_distinctes():
    blocs = [{"identite": {"identifiant_natif": nom}} for nom in ("8:0", "8:16")]
    sections = {"blocs": {"ressources": blocs}}
    erreur = {"section": "blocs", "code": "echec_commande"}
    bilan = {"section": "blocs", "code": "smart_budget_collecte"}
    causes = [{**erreur, "ressource": bloc["identite"]} for bloc in blocs]
    expiration = {"section": "blocs", "code": "budget_epuise"}
    traduire = stockage_local._diagnostics_publics
    assert traduire(sections, [], [*causes, expiration, bilan]) == [erreur, bilan]
    assert traduire(sections, [], [*causes, causes[1]]) == [erreur, erreur]
    assert traduire(sections, [], [bilan, expiration, bilan]) == [bilan, bilan]


@pytest.fixture
def surveiller_compteur(monkeypatch):
    debiter = BudgetStockage.consommer

    def consommer(budget, nombre):
        assert budget.compteur_fiable, "Débit sur un compteur invalidé"
        debiter(budget, nombre)

    monkeypatch.setattr(BudgetStockage, "consommer", consommer)
    for nom in ("octets_consommes", "octets_restants"):
        getter = getattr(BudgetStockage, nom).fget

        def lire(budget, getter=getter):
            assert budget.compteur_fiable, "Consultation d'un compteur invalidé"
            return getter(budget)

        monkeypatch.setattr(BudgetStockage, nom, property(lire))


@pytest.mark.parametrize("inconnu", [False, True])
def test_interdiction_initiale_et_invocation_independante(
    monkeypatch, surveiller_compteur, simuler_montages_stockage, inconnu,
):
    creer = BudgetStockage.creer
    racines = []

    def demarrer(**options):
        budget = creer(**options)
        if not racines:
            budget.signaler_violation(volume_inconnu=inconnu)
        racines.append(budget)
        return budget

    monkeypatch.setattr(BudgetStockage, "creer", staticmethod(demarrer))
    resultat = stockage_local.etat_stockage_local()
    assert resultat["statut"] == "indisponible"
    assert all(s["ressources"] is None and s["couverture"] == "inconnue" for s in resultat["sections"].values())
    assert {d["code"] for d in resultat["diagnostics"]} == {"acquisition_interdite", "couverture_non_etablie"}
    assert racines[0].compteur_fiable is not inconnu
    assert simuler_montages_stockage([])["statut"] == "complete"
    assert len(racines) == 2 and racines[0] is not racines[1]


def test_interruption_mesures_fs(simuler_montages_stockage, donnees_stockage, surveiller_compteur):
    from tests.stockage.linux.test_stockage_montages import compteurs_fs, montage

    appels = []

    def mesurer(montage, echeance, *, budget):
        appels.append(montage)
        if len(appels) == 1:
            return compteurs_fs(), None
        budget.signaler_violation(volume_inconnu=True)
        raise AcquisitionInterdite("confidentiel")

    resultat = simuler_montages_stockage(
        [montage(), montage(43, appareil="8:16", cible="/b", source="/dev/sdb"),
         montage(44, appareil="8:32", cible="/c", source="/dev/sdc")],
        blocs=[donnees_stockage.bloc(n, m) for n, m in (("sda", "8:0"), ("sdb", "8:16"), ("sdc", "8:32"))],
        sonde=mesurer,
    )
    fs = resultat["sections"]["systemes_fichiers"]
    assert len(appels) == 2 and fs["couverture"] == "complete"
    assert sum(r["metriques"]["inodes_totaux"]["valeur"] == "1000" for r in fs["ressources"]) == 1
    assert sum(d["code"] == "acquisition_interdite" and "ressource" in d for d in resultat["diagnostics"]) == 2
    assert resultat["statut"] == "partielle" and "confidentiel" not in repr(resultat)
    assert resultat["sections"]["lvm_pv"]["ressources"] is None
    assert not stockage_montages._VERROU_MESURES.locked()


def test_interruption_lvm(monkeypatch, donnees_stockage, surveiller_compteur):
    from tests.stockage.linux.test_stockage_lvm import pv_lvm

    appels = []

    def lire(genre, *, budget):
        appels.append(genre)
        if genre == "pv":
            return [pv_lvm()], "avertissement_lvm"
        budget.signaler_violation(volume_inconnu=True)
        raise AcquisitionInterdite

    monkeypatch.setattr(stockage_blocs, "_collecter_lsblk", lambda *, budget: ([donnees_stockage.bloc()], None))
    monkeypatch.setattr(stockage_montages, "_collecter_findmnt", lambda *, budget: ([], None))
    monkeypatch.setattr(stockage_lvm, "_lire_rapport_lvm", lire)
    resultat = stockage_local.etat_stockage_local()
    sections = resultat["sections"]
    assert appels == ["pv", "vg"] and sections["lvm_pv"]["ressources"]
    assert sections["montages"]["ressources"] == []
    assert "avertissement_lvm" in donnees_stockage.codes(resultat)
    assert all(sections[n]["ressources"] is None for n in ("lvm_vg", "lvm_lv", "zfs_pools"))
    assert not stockage_lvm._VERROU_LVM.locked()


@pytest.mark.parametrize("exception", [AcquisitionInterdite, KeyboardInterrupt, SystemExit])
def test_interruption_pendant_lecture_nettoie_le_processus(monkeypatch, simuler_processus_stockage, exception):
    from labpilot.stockage import stockage_processus

    enfant, appels, _ = simuler_processus_stockage(stdout=b"rapport")
    lectures = []

    def interrompre(fd, taille):
        lectures.append(fd)
        raise exception("confidentiel")

    monkeypatch.setattr(stockage_processus.os, "read", interrompre)
    if exception is AcquisitionInterdite:
        resultat = stockage_local.etat_stockage_local()
        assert resultat["statut"] == "indisponible" and "confidentiel" not in repr(resultat)
    else:
        with pytest.raises(exception):
            stockage_local.etat_stockage_local()
    assert len(lectures) == len(appels) == 1
    assert enfant.stdout.ferme and enfant.stderr.ferme and enfant.termine
    assert not stockage_processus._VERROU_LSBLK.locked()


@pytest.mark.parametrize("inconnu", [False, True])
def test_retour_de_lecture_apres_interdiction(monkeypatch, simuler_processus_stockage, surveiller_compteur, inconnu):
    from labpilot.stockage import stockage_processus

    budget = BudgetStockage.creer()
    monkeypatch.setattr(BudgetStockage, "creer", staticmethod(lambda **kwargs: budget))
    enfant, appels, _ = simuler_processus_stockage(stdout=b"rapport")
    lire = stockage_processus.os.read

    def invalider(fd, taille):
        bloc = lire(fd, taille)
        budget.signaler_violation(volume_inconnu=inconnu)
        return bloc

    monkeypatch.setattr(stockage_processus.os, "read", invalider)
    resultat = stockage_local.etat_stockage_local()
    assert len(appels) == 1 and enfant.stdout.ferme and enfant.stderr.ferme
    assert resultat["statut"] == "indisponible" and budget.compteur_fiable is not inconnu
    if not inconnu:
        assert budget.octets_consommes == len(b"rapport")


@pytest.mark.parametrize("inconnu", [False, True])
def test_retour_passif_apres_interdiction(surveiller_compteur, inconnu):
    from labpilot.stockage.smart.stockage_smart_budget import BudgetSmart, LecturePassive

    budget = BudgetStockage.creer()

    def lire(operation, chemin, *, limite):
        budget.signaler_violation(volume_inconnu=inconnu)
        return LecturePassive(b"x", "complet")

    with pytest.raises(AcquisitionInterdite):
        BudgetSmart(racine=budget).acquerir(SimpleNamespace(acquerir_borne=lire), "hote", "simule", 1)
    assert budget.compteur_fiable is not inconnu
    if not inconnu:
        assert budget.octets_consommes == 1


def test_retour_lvm_invalide_conserve_pv_et_cause(monkeypatch, donnees_stockage, surveiller_compteur):
    from tests.stockage.linux.test_stockage_lvm import pv_lvm, vg_lvm

    appels = []

    def lire(genre, *, budget):
        appels.append(genre)
        if genre == "pv":
            return [pv_lvm()], None
        budget.signaler_violation(volume_inconnu=True)
        return [vg_lvm()], "avertissement_lvm"

    monkeypatch.setattr(stockage_blocs, "_collecter_lsblk", lambda *, budget: ([donnees_stockage.bloc()], None))
    monkeypatch.setattr(stockage_montages, "_collecter_findmnt", lambda *, budget: ([], None))
    monkeypatch.setattr(stockage_lvm, "_lire_rapport_lvm", lire)
    resultat = stockage_local.etat_stockage_local()
    assert appels == ["pv", "vg"] and resultat["sections"]["lvm_pv"]["ressources"]
    assert resultat["sections"]["lvm_vg"]["ressources"] is None
    assert {d["code"] for d in resultat["diagnostics"] if d["section"] == "lvm_vg"} == {
        "avertissement_lvm", "acquisition_interdite", "couverture_non_etablie",
    }


@pytest.mark.parametrize("cause", [None, "mesure_echec"])
def test_retour_sonde_invalide_conserve_mesure_precedente(simuler_montages_stockage, donnees_stockage, cause):
    from tests.stockage.linux.test_stockage_montages import compteurs_fs, montage

    appels = []

    def mesurer(cible, echeance, *, budget):
        appels.append(cible)
        if len(appels) == 1:
            return compteurs_fs(), None
        budget.signaler_violation(volume_inconnu=False)
        return compteurs_fs(f_files=9999), cause

    resultat = simuler_montages_stockage(
        [montage(), montage(43, appareil="8:16", cible="/b", source="/dev/sdb")],
        blocs=[donnees_stockage.bloc(), donnees_stockage.bloc("sdb", "8:16")], sonde=mesurer,
    )
    fs = resultat["sections"]["systemes_fichiers"]
    assert len(appels) == 2 and fs["couverture"] == "complete"
    assert {r["metriques"]["inodes_totaux"]["valeur"] for r in fs["ressources"]} == {"1000", None}
    causes = [d for d in resultat["diagnostics"] if d["section"] == "systemes_fichiers"]
    attendus = {"acquisition_interdite", "information_indisponible"}
    if cause:
        attendus.add(cause)
    assert {d["code"] for d in causes} == attendus
    cible, = [r["identite"] for r in fs["ressources"] if r["metriques"]["inodes_totaux"]["valeur"] is None]
    assert all(d["ressource"] == cible for d in causes)
