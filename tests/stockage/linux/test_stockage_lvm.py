import json
from types import SimpleNamespace

import pytest

from labpilot.stockage.linux import stockage_blocs, stockage_local, stockage_lvm, stockage_montages
from labpilot.stockage import stockage_processus
from labpilot.stockage.stockage_budget import BudgetStockage


pytestmark = pytest.mark.usefixtures("interdire_commandes_stockage")


@pytest.fixture(autouse=True)
def _simuler_zfs_pour_lvm(monkeypatch, zfs_vide):
    collecter = stockage_local.etat_stockage_local

    def inventaire():
        zfs_vide()
        return collecter()

    monkeypatch.setattr(stockage_local, "etat_stockage_local", inventaire)


def uuid_lvm(numero):
    return f"A{numero:05d}-bcDE-Fghi-JKLm-nOpQ-rSTu-V01234"


def pv_lvm(numero=1, nom="/dev/sda", vg=10, **champs):
    return {"pv_uuid": uuid_lvm(numero), "pv_name": nom, "pv_size": "1000", "pv_free": "500", "pv_major": "8",
            "pv_minor": "0", "vg_uuid": uuid_lvm(vg), "vg_name": "groupe", **champs}


def vg_lvm(numero=10, nom="groupe", **champs):
    return {"vg_uuid": uuid_lvm(numero), "vg_name": nom, "vg_size": "2000", "vg_free": "800", **champs}


def lv_lvm(numero=20, nom="volume", vg=10, **champs):
    return {"lv_uuid": uuid_lvm(numero), "lv_name": nom, "vg_uuid": uuid_lvm(vg), "vg_name": "groupe",
            "lv_size": "200", "lv_attr": "-wi-a-----", "segtype": "linear",
            "origin": "", "origin_uuid": "", **champs}


def inventaire_lvm(donnees_stockage, monkeypatch, *, pv=(), vg=(), lv=(), erreurs=None, blocs=None):
    rapports = {"pv": (list(pv), None), "vg": (list(vg), None), "lv": (list(lv), None), **(erreurs or {})}
    monkeypatch.setattr(stockage_lvm, "_rapports_lvm", lambda *, budget: rapports)
    monkeypatch.setattr(stockage_blocs, "_collecter_lsblk", lambda *, budget: ([donnees_stockage.bloc()] if blocs is None else blocs, None))
    monkeypatch.setattr(stockage_montages, "_collecter_findmnt", lambda *, budget: ([], None))
    return stockage_local.etat_stockage_local()


def lvm_du(donnees_stockage, resultat, genre):
    return donnees_stockage.index_section(resultat, f"lvm_{genre}")


def relations_par_type(ressource):
    return {lien["type"]: lien for lien in ressource["relations"]["valeur"]}


def test_pv_vg_lv_classiques_et_allocation_distincte(donnees_stockage, monkeypatch):
    pv = [pv_lvm(), pv_lvm(2, "/dev/sdb", pv_minor="16", pv_free="300")]
    resultat = inventaire_lvm(donnees_stockage, monkeypatch, pv=pv, vg=[vg_lvm()], lv=[lv_lvm()], blocs=[donnees_stockage.bloc(), donnees_stockage.bloc("sdb", "8:16")])
    assert resultat["statut"] == "complete" and resultat["diagnostics"] == []
    assert set(lvm_du(donnees_stockage, resultat, "pv")) == {uuid_lvm(1), uuid_lvm(2)}
    for identifiant, appareil in [(uuid_lvm(1), "8:0"), (uuid_lvm(2), "8:16")]:
        ressource = lvm_du(donnees_stockage, resultat, "pv")[identifiant]
        relations = relations_par_type(ressource)
        assert relations["porte_sur_bloc"]["cible"]["identifiant_natif"] == appareil
        assert relations["appartient_a_vg"]["cible"]["identifiant_natif"] == uuid_lvm(10)
        assert all(relation["etat"] == "confirmee" for relation in relations.values())
    vg = lvm_du(donnees_stockage, resultat, "vg")[uuid_lvm(10)]
    assert vg["capacites"]["capacite_utilisee_octets"]["valeur"] == "1200"
    assert vg["capacites"]["capacite_utilisee_octets"]["provenance"]["perimetre_mesure"]["portee"] == "allocation_vg_lvm"
    assert vg["occupation"]["utilisation_reelle"]["valeur"] == 6000
    lv = lvm_du(donnees_stockage, resultat, "lv")[uuid_lvm(20)]
    assert lv["capacites"]["capacite_totale_octets"]["valeur"] == "200"
    assert lv["capacites"]["capacite_provisionnee_octets"]["valeur"] == "200"
    assert lv["capacites"]["capacite_utilisee_octets"] == {"etat": "inconnu", "valeur": None}
    assert lv["occupation"]["utilisation_reelle"]["etat"] == "inconnu"
    assert lv["sante"]["etat"] == "non_demande"
    assert "capacite_physique_octets" not in lv["capacites"]
    assert set(resultat) == {"statut", "perimetre", "sections", "diagnostics"}


def test_thin_pool_interne_thin_volume_et_snapshot(donnees_stockage, monkeypatch):
    lv = [
        lv_lvm(20, "pool", segtype="thin-pool", lv_attr="twi-a-tz--", lv_size="1000", data_percent="12.345",
               metadata_percent="0.005", data_lv="[pool_tdata]", data_lv_uuid=uuid_lvm(23),
               metadata_lv="pool_tmeta", metadata_lv_uuid=uuid_lvm(24)),
        lv_lvm(21, "thin", segtype="thin", lv_attr="Vwi-a-tz--", lv_size="8000", pool_lv="pool",
               pool_lv_uuid=uuid_lvm(20), data_percent="0.00"),
        lv_lvm(22, "instantane", segtype="thin", lv_attr="Vri-a-tz--", pool_lv="pool", origin="thin",
               origin_uuid=uuid_lvm(21), data_percent=""),
        lv_lvm(23, "[pool_tdata]", lv_attr="Twi-ao----", lv_role="private,thin,pool,data"),
        lv_lvm(24, "[pool_tmeta]", lv_attr="ewi-ao----", lv_role="private,thin,pool,metadata"),
        lv_lvm(25, "snapshot-classique", lv_attr="swi-a-s---", origin_uuid=uuid_lvm(26)),
        lv_lvm(26, "origine-classique", lv_attr="owi-a-----"),
    ]
    resultat = inventaire_lvm(donnees_stockage, monkeypatch, vg=[vg_lvm()], lv=lv)
    assert resultat["statut"] == "complete" and resultat["diagnostics"] == []
    assert json.dumps(resultat) == json.dumps(inventaire_lvm(donnees_stockage, monkeypatch, vg=[vg_lvm()], lv=reversed(lv)))
    volumes = lvm_du(donnees_stockage, resultat, "lv")
    pool, thin, snapshot, donnees, meta, classique, _ = [volumes[uuid_lvm(i)] for i in range(20, 27)]
    assert pool["identite"]["type_ressource"] == "lvm_thin_pool"
    assert thin["identite"]["type_ressource"] == "lvm_thin_volume"
    assert snapshot["identite"]["type_ressource"] == "lvm_snapshot_thin"
    assert classique["identite"]["type_ressource"] == "lvm_snapshot"
    assert donnees["identite"]["type_ressource"] == meta["identite"]["type_ressource"] == "lvm_lv_interne"
    assert pool["metriques"]["occupation_data_rapportee"]["valeur"] == 1235
    assert pool["metriques"]["occupation_metadonnees_rapportee"]["valeur"] == 1
    assert pool["metriques"]["occupation_metadonnees_rapportee"]["provenance"]["perimetre_mesure"]["portee"] == "thin_pool_metadata"
    assert thin["metriques"]["occupation_data_rapportee"]["valeur"] == 0
    assert thin["metriques"]["occupation_data_rapportee"]["provenance"]["perimetre_mesure"]["portee"] == "thin_volume_data"
    assert thin["metriques"]["occupation_metadonnees_rapportee"]["etat"] == "non_applicable"
    assert snapshot["metriques"]["occupation_data_rapportee"]["etat"] == "inconnu"
    assert thin["capacites"]["capacite_provisionnee_octets"]["valeur"] == "8000"
    assert thin["occupation"]["provisionnement_logique"]["etat"] == "inconnu"
    assert pool["capacites"]["capacite_utilisee_octets"]["etat"] == "inconnu"
    assert relations_par_type(pool)["donnees_du_pool"]["cible"] == donnees["identite"]
    assert relations_par_type(pool)["metadonnees_du_pool"]["cible"] == meta["identite"]
    assert relations_par_type(snapshot)["adosse_a_thin_pool"]["provenance"]["preuve"] == "nom_unique_dans_vg"
    assert relations_par_type(snapshot)["snapshot_de"]["cible"] == thin["identite"]
    assert snapshot["attributs"]["lecture_seule"]["valeur"] is True


@pytest.mark.parametrize("valeur,attendu", [
    ("  9007199254740993.000  ", "9007199254740993"), (2**128 - 1, str(2**128 - 1)), ("0.0", "0"),
    ("1.1", None), ("<1024", None), ("1e3", None), ("1024B", None), ("-1", None),
    (1.0, None), (True, None), (str(2**128), None),
])
def test_tailles_lvm_sans_arrondi(donnees_stockage, monkeypatch, valeur, attendu):
    resultat = inventaire_lvm(donnees_stockage, monkeypatch, vg=[vg_lvm(vg_size=valeur, vg_free="0")])
    vg, = lvm_du(donnees_stockage, resultat, "vg").values()
    assert vg["capacites"]["capacite_totale_octets"]["valeur"] == attendu
    assert vg["capacites"]["capacite_disponible_octets"]["valeur"] == "0"
    assert ("mesures_lvm_invalides" in donnees_stockage.codes(resultat)) == (attendu is None)


def test_compteurs_pv_incoherents_et_pv_orphelin(donnees_stockage, monkeypatch):
    resultat = inventaire_lvm(donnees_stockage, monkeypatch, pv=[pv_lvm(vg_uuid="", vg_name="", pv_size="99", pv_free="100")])
    pv, = lvm_du(donnees_stockage, resultat, "pv").values()
    assert pv["capacites"]["capacite_utilisee_octets"]["etat"] == "inconnu"
    assert pv["occupation"]["utilisation_reelle"]["etat"] == "inconnu"
    assert pv["capacites"]["capacite_totale_octets"]["valeur"] == "99"
    assert pv["capacites"]["capacite_disponible_octets"]["valeur"] == "100"
    assert set(relations_par_type(pv)) == {"porte_sur_bloc"}
    assert "capacites_lvm_incoherentes" in donnees_stockage.codes(resultat)


@pytest.mark.parametrize("valeur", ["100.001", "12%", "<1", "1e1", True, 12.5])
def test_pourcentages_lvm_invalides(donnees_stockage, monkeypatch, valeur):
    volume = lv_lvm(segtype="thin-pool", lv_attr="twi-a-tz--", data_percent=valeur, metadata_percent="100.00")
    resultat = inventaire_lvm(donnees_stockage, monkeypatch, vg=[vg_lvm()], lv=[volume])
    pool, = lvm_du(donnees_stockage, resultat, "lv").values()
    assert pool["metriques"]["occupation_data_rapportee"]["etat"] == "inconnu"
    assert pool["metriques"]["occupation_metadonnees_rapportee"]["valeur"] == 10000
    assert "mesures_lvm_invalides" in donnees_stockage.codes(resultat)


def test_nom_de_pool_unique_dans_le_vg_et_non_global(donnees_stockage, monkeypatch):
    pool_a = lv_lvm(20, "pool", segtype="thin-pool", lv_attr="twi-a-tz--")
    pool_b = lv_lvm(21, "pool", 11, vg_name="autre", segtype="thin-pool", lv_attr="twi-a-tz--")
    thin_a = lv_lvm(22, "thin", segtype="thin", lv_attr="Vwi-a-tz--", pool_lv="pool")
    thin_b = lv_lvm(23, "thin", 11, vg_name="autre", segtype="thin", lv_attr="Vwi-a-tz--", pool_lv="pool")
    groupes = [vg_lvm(), vg_lvm(11, "autre")]
    resultat = inventaire_lvm(donnees_stockage, monkeypatch, vg=groupes, lv=[pool_a, pool_b, thin_a, thin_b])
    volumes = lvm_du(donnees_stockage, resultat, "lv")
    for thin, pool in [(22, 20), (23, 21)]:
        lien = relations_par_type(volumes[uuid_lvm(thin)])["adosse_a_thin_pool"]
        assert lien["cible"] == volumes[uuid_lvm(pool)]["identite"] and lien["etat"] == "confirmee"
    resultat = inventaire_lvm(donnees_stockage, monkeypatch, vg=groupes, lv=[pool_a, {**pool_a, "lv_uuid": uuid_lvm(24)}, thin_a])
    lien = relations_par_type(lvm_du(donnees_stockage, resultat, "lv")[uuid_lvm(22)])["adosse_a_thin_pool"]
    assert lien["etat"] == "non_resolue" and lien["cible"] == {"reference_native": "pool"}


def test_uuid_contradictoires_et_rapports_successifs(donnees_stockage, monkeypatch):
    resultat = inventaire_lvm(donnees_stockage, monkeypatch, pv=[pv_lvm(vg_name="ancien-nom")], vg=[vg_lvm()], lv=[
        lv_lvm(20), lv_lvm(20, lv_size="201"), lv_lvm(21, "autre", vg_name="ancien-nom"),
        lv_lvm(22, "pool", segtype="thin-pool", lv_attr="twi-a-tz--"),
        lv_lvm(23, "thin", segtype="thin", lv_attr="Vwi-a-tz--", pool_lv="nom-divergent", pool_lv_uuid=uuid_lvm(22)),
        {"lv_uuid": "UUID-PRIVE-INVALIDE"},
    ])
    assert resultat["statut"] == "partielle"
    assert resultat["sections"]["lvm_lv"]["nombre_rejets"] == 3
    assert {"identites_lvm_contradictoires", "lignes_rejetees", "relation_non_resolue"} <= donnees_stockage.codes(resultat)
    volumes = lvm_du(donnees_stockage, resultat, "lv")
    assert uuid_lvm(20) not in volumes and "UUID-PRIVE-INVALIDE" not in json.dumps(resultat)
    assert relations_par_type(lvm_du(donnees_stockage, resultat, "pv")[uuid_lvm(1)])["appartient_a_vg"]["etat"] == "non_resolue"
    assert relations_par_type(volumes[uuid_lvm(21)])["appartient_a_vg"]["etat"] == "non_resolue"
    assert relations_par_type(volumes[uuid_lvm(23)])["adosse_a_thin_pool"]["etat"] == "non_resolue"


def test_pas_de_resolution_par_nom_avec_rapport_lv_incomplet(donnees_stockage, monkeypatch):
    pool = lv_lvm(20, "pool", segtype="thin-pool", lv_attr="twi-a-tz--")
    thin = lv_lvm(21, "thin", segtype="thin", lv_attr="Vwi-a-tz--", pool_lv="pool")
    resultat = inventaire_lvm(donnees_stockage, monkeypatch, vg=[vg_lvm()], erreurs={"lv": ([pool, thin], "avertissement_lvm")})
    relation = relations_par_type(lvm_du(donnees_stockage, resultat, "lv")[uuid_lvm(21)])["adosse_a_thin_pool"]
    assert relation["etat"] == "non_resolue" and resultat["sections"]["lvm_lv"]["couverture"] == "inconnue"


@pytest.mark.parametrize("modifications", [{"pv_major": None}, {"pv_minor": "1"}, {"pv_name": "/dev/sdb"},
                                            {"pv_size": "1025"}, {"pv_name": "/chemin-a-masquer/sda"}])
def test_pv_vers_bloc_exige_plus_que_le_nom(donnees_stockage, monkeypatch, modifications):
    resultat = inventaire_lvm(donnees_stockage, monkeypatch, pv=[pv_lvm(**modifications)], vg=[vg_lvm()])
    pv, = lvm_du(donnees_stockage, resultat, "pv").values()
    assert relations_par_type(pv)["porte_sur_bloc"]["etat"] == "non_resolue"
    assert "chemin-a-masquer" not in json.dumps(resultat)


def test_classification_inconnue_et_confidentialite(donnees_stockage, monkeypatch):
    volume = lv_lvm(lv_attr="twi-a-tz--", segtype="thin", lv_name="/chemin-prive",
                    lv_tags="secret-prive", origin="/autre-chemin-prive")
    resultat = inventaire_lvm(donnees_stockage, monkeypatch, vg=[vg_lvm()], lv=[volume])
    ressource, = lvm_du(donnees_stockage, resultat, "lv").values()
    assert ressource["identite"]["type_ressource"] == "lvm_lv"
    assert ressource["attributs"]["genre_bloc"]["etat"] == "inconnu"
    assert ressource["metriques"]["occupation_data_rapportee"]["etat"] == "inconnu"
    assert {"classification_lvm_inconnue", "relations_lvm_incompletes"} <= donnees_stockage.codes(resultat)
    assert "prive" not in json.dumps(resultat)


def test_couverture_lvm_et_conservation_des_sections(donnees_stockage, monkeypatch):
    resultat = inventaire_lvm(donnees_stockage, monkeypatch, vg=[vg_lvm()], erreurs={
        "pv": (None, "outil_absent"), "lv": ([], "avertissement_lvm"),
    })
    assert resultat["statut"] == "partielle"
    assert resultat["sections"]["lvm_pv"]["etat"] == "indisponible"
    assert resultat["sections"]["lvm_lv"]["etat"] == "inconnu"
    assert resultat["sections"]["lvm_lv"]["ressources"] is None
    assert set(lvm_du(donnees_stockage, resultat, "vg")) == {uuid_lvm(10)} and set(donnees_stockage.ressources(resultat)) == {"8:0"}
    limite = inventaire_lvm(donnees_stockage, monkeypatch, erreurs={"lv": ([], "permissions_insuffisantes")})
    assert limite["sections"]["lvm_lv"]["couverture"] == "limitee" and limite["sections"]["lvm_lv"]["ressources"] == []
    complet = inventaire_lvm(donnees_stockage, monkeypatch)
    assert complet["statut"] == "complete"
    assert complet["sections"]["lvm_lv"]["couverture"] == "complete" and complet["sections"]["lvm_lv"]["ressources"] == []


@pytest.mark.parametrize("genre,binaire,colonnes", [
    ("pv", "pvs", "pv_uuid,pv_name,pv_size,pv_free,vg_uuid,vg_name,pv_major,pv_minor"),
    ("vg", "vgs", "vg_uuid,vg_name,vg_size,vg_free"),
    ("lv", "lvs", "lv_uuid,lv_name,vg_uuid,lv_size,lv_attr,segtype,pool_lv,data_percent,metadata_percent,"
                  "vg_name,pool_lv_uuid,origin,origin_uuid,lv_role,data_lv,data_lv_uuid,metadata_lv,metadata_lv_uuid"),
])
def test_commandes_lvm_fixes(simuler_processus_stockage, genre, binaire, colonnes):
    stdout = json.dumps({"report": [{genre: []}]}).encode()
    processus, appels, _ = simuler_processus_stockage(stdout=stdout)
    assert stockage_lvm._lire_rapport_lvm(genre) == ([], None)
    args, options = appels[0]
    assert args[0] == (f"/usr/bin/{binaire}", "--readonly", "--reportformat", "json", "--units", "b", "--nosuffix",
                       *(("--all",) if genre == "lv" else ()), "--options", colonnes)
    assert options["env"] == {"LC_ALL": "C", "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}
    assert options["shell"] is False and options["start_new_session"] is True
    assert processus.attentes and processus.attentes[0] <= 2


@pytest.mark.parametrize("stdout,stderr,retour,code", [
    (b"", b"  /dev/prive: open failed: Permission denied", 5, "permissions_insuffisantes"),
    (b"", b"  Unrecognised field: prive", 5, "format_non_supporte"),
    (b"", b"prive", 5, "echec_commande"), (b"prive", b"", 0, "structure_invalide"),
    (b'{"report":[]}', b"", 0, "structure_invalide"),
    (b'{"report":[{"lv":[]}]}', b"", 0, "structure_invalide"),
    (b'{"report":[{"vg":[]}]}', b"warning prive", 0, "avertissement_lvm"),
    (b"x" * (1024**2 + 1), b"", 0, "sortie_trop_grande"),
])
def test_diagnostics_du_lanceur_lvm(simuler_processus_stockage, stdout, stderr, retour, code):
    simuler_processus_stockage(stdout, stderr, retour)
    lignes, diagnostic = stockage_lvm._lire_rapport_lvm("vg")
    assert diagnostic == code and "prive" not in str((lignes, diagnostic))


def test_decimaux_json_lvm_lus_sans_flottant(simuler_processus_stockage):
    stdout = b'{"report":[{"vg":[{"vg_size":9007199254740993.0,"vg_free":1.25}]}]}'
    simuler_processus_stockage(stdout=stdout)
    lignes, code = stockage_lvm._lire_rapport_lvm("vg")
    assert code is None and lignes == [{"vg_size": "9007199254740993.0", "vg_free": "1.25"}]


def test_outils_lvm_absents_et_recherche_limitee(monkeypatch):
    chemins = []

    def absent(arguments, **_):
        chemins.append(arguments[0])
        raise FileNotFoundError

    monkeypatch.setattr(stockage_processus.subprocess, "Popen", absent)
    assert stockage_lvm._rapports_lvm() == dict.fromkeys(("pv", "vg", "lv"), (None, "outil_absent"))
    assert chemins == [f"{racine}/{outil}" for outil in ("pvs", "vgs", "lvs")
                       for racine in ("/usr/bin", "/bin", "/usr/sbin", "/sbin")]


@pytest.mark.parametrize("interruption", [False, True])
def test_processus_lvm_residuel_suspend_les_trois_commandes(simuler_processus_stockage, monkeypatch, interruption):
    processus, appels, _ = simuler_processus_stockage(bloque=True, delai_flux=True)
    if interruption:
        def interrompre(*_):
            raise KeyboardInterrupt

        with monkeypatch.context() as contexte:
            contexte.setattr(stockage_processus, "_lire_flux", interrompre)
            with pytest.raises(KeyboardInterrupt):
                stockage_lvm._rapports_lvm()
    else:
        assert stockage_lvm._rapports_lvm() == {
            "pv": (None, "delai_depasse"), "vg": (None, "processus_lvm_residuel"), "lv": (None, "processus_lvm_residuel"),
        }
    assert stockage_processus._PROCESSUS_RESIDUELS == {"lvm": processus}
    assert processus.attentes == [0.2] and len(appels) == 1
    assert stockage_lvm._rapports_lvm() == dict.fromkeys(("pv", "vg", "lv"), (None, "processus_lvm_residuel"))
    assert len(appels) == 1
    simuler_processus_stockage(stdout=b'{"blockdevices":[]}')
    assert stockage_blocs._collecter_lsblk() == ([], None)
    assert stockage_processus._PROCESSUS_RESIDUELS == {"lvm": processus}


def test_relations_lv_cycliques_et_composants_contradictoires(donnees_stockage, monkeypatch):
    lignes = [
        lv_lvm(20, "snapshot-a", segtype="snapshot", lv_attr="swi-a-s---", origin_uuid=uuid_lvm(21)),
        lv_lvm(21, "snapshot-b", segtype="snapshot", lv_attr="swi-a-s---", origin_uuid=uuid_lvm(20)),
        lv_lvm(22, "pool", segtype="thin-pool", lv_attr="twi-a-tz--",
               data_lv_uuid=uuid_lvm(23), metadata_lv_uuid=uuid_lvm(23)),
        lv_lvm(23, "[interne]", lv_attr="Twi-ao----"),
    ]
    resultat = inventaire_lvm(donnees_stockage, monkeypatch, vg=[vg_lvm()], lv=lignes)
    volumes = lvm_du(donnees_stockage, resultat, "lv")
    for id_, type_ in [(20, "snapshot_de"), (21, "snapshot_de"), (22, "donnees_du_pool"),
                       (22, "metadonnees_du_pool")]:
        assert relations_par_type(volumes[uuid_lvm(id_)])[type_]["etat"] == "non_resolue"
    assert resultat["statut"] == "partielle"


@pytest.mark.parametrize("references,attendus", [
    ({}, {}),
    ({"data_lv_uuid": uuid_lvm(24)}, {"donnees_du_pool": "confirmee"}),
    ({"metadata_lv_uuid": uuid_lvm(24), "data_lv": "/donnees-privees"}, {"metadonnees_du_pool": "confirmee"}),
    ({"data_lv_uuid": uuid_lvm(99)}, {"donnees_du_pool": "non_resolue"}),
])
def test_thin_pool_composants_attendus_sans_reference_inventee(donnees_stockage, monkeypatch, references, attendus):
    pool = lv_lvm(20, "pool", segtype="thin-pool", lv_attr="twi-a-tz--", data_percent="42.5",
                  metadata_percent="1.25", **references)
    composant = lv_lvm(24, "[interne]", lv_attr="ewi-ao----" if "metadata_lv_uuid" in references else "Twi-ao----")
    resultat = inventaire_lvm(donnees_stockage, monkeypatch, vg=[vg_lvm()], lv=[pool, composant])
    observe = lvm_du(donnees_stockage, resultat, "lv")[uuid_lvm(20)]
    liens = relations_par_type(observe)
    assert liens.pop("appartient_a_vg")["etat"] == "confirmee"
    assert {nom: lien["etat"] for nom, lien in liens.items()} == attendus
    assert any(d["code"] == "relations_lvm_incompletes" and d["ressource"] == observe["identite"]
               for d in resultat["diagnostics"])
    assert observe["metriques"]["occupation_data_rapportee"]["valeur"] == 4250
    assert observe["metriques"]["occupation_metadonnees_rapportee"]["valeur"] == 125
    assert "/donnees-privees" not in json.dumps(resultat)
    assert resultat["statut"] == "partielle"


@pytest.mark.parametrize("origine,colonnes_absentes,classe,reference", [
    ({}, (), "thin_volume", None),
    ({}, ("origin", "origin_uuid"), None, None),
    ({}, ("origin_uuid",), None, None),
    ({"origin": None, "origin_uuid": None}, (), None, None),
    ({"origin": "/origine-privee", "origin_uuid": "invalide"}, (), None, None),
    ({"origin": "/origine-privee", "origin_uuid": uuid_lvm(99)}, (), None, uuid_lvm(99)),
    ({"origin_uuid": uuid_lvm(99)}, ("origin",), "snapshot_thin", uuid_lvm(99)),
    ({"origin": "origine-inventaire"}, ("origin_uuid",), "snapshot_thin", "origine-inventaire"),
])
def test_classification_thin_selon_la_qualite_de_l_origine(
    donnees_stockage, monkeypatch, origine, colonnes_absentes, classe, reference,
):
    thin = lv_lvm(21, "thin", segtype="thin", lv_attr="Vwi-a-tz--", pool_lv_uuid=uuid_lvm(20), data_percent="25", **origine)
    for colonne in colonnes_absentes:
        del thin[colonne]
    pool = lv_lvm(20, "pool", segtype="thin-pool", lv_attr="twi-a-tz--")
    resultat = inventaire_lvm(donnees_stockage, monkeypatch, vg=[vg_lvm()], lv=[pool, thin])
    observe = lvm_du(donnees_stockage, resultat, "lv")[uuid_lvm(21)]
    assert observe["identite"]["type_ressource"] == ("lvm_snapshot_thin" if classe == "snapshot_thin" else "lvm_thin_volume")
    assert observe["attributs"]["genre_bloc"]["valeur"] == classe
    liens = relations_par_type(observe)
    assert liens["adosse_a_thin_pool"]["etat"] == liens["appartient_a_vg"]["etat"] == "confirmee"
    if reference:
        assert liens["snapshot_de"]["etat"] == "non_resolue"
        assert liens["snapshot_de"]["cible"] == {"reference_native": reference}
    else:
        assert "snapshot_de" not in liens
    assert any(d["code"] == "classification_lvm_inconnue" and d["ressource"] == observe["identite"]
               for d in resultat["diagnostics"]) == (classe is None)
    assert observe["metriques"]["occupation_data_rapportee"]["valeur"] == 2500
    assert observe["capacites"]["capacite_provisionnee_octets"]["valeur"] == "200"
    assert "origine-privee" not in json.dumps(resultat)


@pytest.mark.parametrize("surcharge", [
    {"origin_uuid": uuid_lvm(22), "origin": "autre"},
    {"origin_uuid": uuid_lvm(21), "origin": "thin"},
    {"origin_uuid": uuid_lvm(20), "origin": "pool"},
])
def test_origine_thin_contradictoire_reste_non_resolue(donnees_stockage, monkeypatch, surcharge):
    pool = lv_lvm(20, "pool", segtype="thin-pool", lv_attr="twi-a-tz--")
    thin = lv_lvm(21, "thin", segtype="thin", lv_attr="Vwi-a-tz--", pool_lv_uuid=uuid_lvm(20), **surcharge)
    resultat = inventaire_lvm(donnees_stockage, monkeypatch, vg=[vg_lvm()], lv=[pool, thin, lv_lvm(22, "origine"), lv_lvm(23, "autre")])
    observe = lvm_du(donnees_stockage, resultat, "lv")[uuid_lvm(21)]
    assert observe["identite"]["type_ressource"] == "lvm_thin_volume"
    assert observe["attributs"]["genre_bloc"]["etat"] == "inconnu"
    liens = relations_par_type(observe)
    assert liens["snapshot_de"]["etat"] == "non_resolue"
    assert liens["adosse_a_thin_pool"]["etat"] == "confirmee"


def test_attributs_thin_et_segment_contradictoires(donnees_stockage, monkeypatch):
    volume = lv_lvm(21, "incoherent", segtype="thin", lv_attr="swi-a-s---", origin_uuid=uuid_lvm(22))
    resultat = inventaire_lvm(donnees_stockage, monkeypatch, vg=[vg_lvm()], lv=[volume, lv_lvm(22, "origine")])
    observe = lvm_du(donnees_stockage, resultat, "lv")[uuid_lvm(21)]
    assert observe["attributs"]["genre_bloc"]["etat"] == "inconnu"
    assert relations_par_type(observe)["snapshot_de"]["etat"] == "non_resolue"


@pytest.mark.parametrize("snapshot_thin,type_origine,permission,pool_origine,confirmee", [
    (False, "classique", "w", None, True), (False, "thin", "w", 20, True),
    (False, "snapshot_thin", "w", 20, True), (False, "pool", "w", None, False),
    (False, "interne", "r", None, False), (False, "snapshot_classique", "r", None, False),
    (True, "thin", "w", 20, True), (True, "snapshot_thin", "w", 20, True),
    (True, "classique", "r", None, True), (True, "thin", "r", 24, True),
    (True, "thin", "w", 24, False), (True, "thin", "w", None, False),
    (True, "classique", "w", None, False), (True, "classique", "R", None, False),
    (True, "pool", "r", None, False), (True, "interne", "r", None, False),
    (True, "snapshot_classique", "r", None, False), (True, "inconnu", "r", None, False),
])
def test_compatibilite_du_snapshot_avec_son_origine(
    donnees_stockage, monkeypatch, snapshot_thin, type_origine, permission, pool_origine, confirmee,
):
    segment, code = {"classique": ("linear", "-"), "thin": ("thin", "V"), "snapshot_thin": ("thin", "V"),
                     "snapshot_classique": ("snapshot", "s"), "pool": ("thin-pool", "t"),
                     "interne": ("linear", "e"), "inconnu": ("indetermine", "-")}[type_origine]
    origine = lv_lvm(22, "origine", segtype=segment, lv_attr=f"{code}{permission}i-a-----",
                      pool_lv_uuid=uuid_lvm(pool_origine) if pool_origine else "",
                      origin_uuid=uuid_lvm(23) if type_origine in {"snapshot_classique", "snapshot_thin"} else "")
    snapshot = lv_lvm(21, "snapshot", segtype="thin" if snapshot_thin else "snapshot",
                       lv_attr="Vwi-a-tz--" if snapshot_thin else "swi-a-s---", origin_uuid=uuid_lvm(22),
                       pool_lv_uuid=uuid_lvm(20) if snapshot_thin else "")
    pools = [lv_lvm(numero, f"pool{numero}", segtype="thin-pool", lv_attr="twi-a-tz--") for numero in (20, 24)]
    resultat = inventaire_lvm(donnees_stockage, monkeypatch, vg=[vg_lvm()], lv=[snapshot, origine, lv_lvm(23, "base"), *pools])
    observe = lvm_du(donnees_stockage, resultat, "lv")[uuid_lvm(21)]
    relations = relations_par_type(observe)
    assert relations["snapshot_de"]["etat"] == ("confirmee" if confirmee else "non_resolue")
    assert relations["appartient_a_vg"]["etat"] == "confirmee"
    if snapshot_thin:
        assert relations["adosse_a_thin_pool"]["etat"] == "confirmee"


_GENRES = ("pv", "vg", "lv")
_TEMPS = "budget_global_temps_epuise"
_VOLUME = "budget_global_volume_epuise"


def _rapport(genre, *lignes):
    return json.dumps({"report": [{genre: lignes}]}).encode()


@pytest.fixture
def simulation_lvm(monkeypatch, simuler_processus_stockage):
    trace = SimpleNamespace(instant=100, enfants=[], pendant={}, apres={}, residuel=None, lectures=[],
                            sorties=[_rapport(g, f()) for g, f in zip(_GENRES, (pv_lvm, vg_lvm, lv_lvm))],
                            erreurs=[b""] * 3)
    trace.horloge = lambda: trace.instant
    trace.budget = BudgetStockage.creer(horloge=trace.horloge)
    nettoyer = stockage_processus._nettoyer_processus

    def executer(famille, chemins, arguments, echeance, **options):
        assert stockage_processus._VERROU_LVM.locked() and famille == "lvm"
        assert options.get("budget") is trace.budget and echeance == trace.instant + 2
        i = _GENRES.index(chemins[0].split("/")[-1][:-1])
        if "lvm" in stockage_processus._PROCESSUS_RESIDUELS:
            # Garder le groupe simulé précédent visible lors du contrôle de sécurité.
            monkeypatch.setattr(stockage_processus.subprocess, "Popen", lambda *a, **k: pytest.fail("Lancement interdit"))
            return stockage_processus._executer_processus(famille, chemins, arguments, echeance, **options)
        enfant, appels, lectures = simuler_processus_stockage(trace.sorties[i], trace.erreurs[i])
        enfant.groupe_residuel = i == trace.residuel
        lire = stockage_processus.os.read

        def lecture(fd, taille):
            if trace.budget is not None:
                assert 0 < taille <= trace.budget.octets_restants
            bloc = lire(fd, taille)
            trace.instant = trace.pendant.get(i, trace.instant)
            return bloc

        monkeypatch.setattr(stockage_processus.os, "read", lecture)
        resultat = stockage_processus._executer_processus(famille, chemins, arguments, echeance, **options)
        if appels:
            assert i == len(trace.enfants) and len(appels) == 1
            args, params = appels[0]
            assert args[0] == (f"/usr/bin/{_GENRES[i]}s", *stockage_lvm._COMMANDES_LVM[_GENRES[i]][1])
            assert not params["shell"] and params["env"] == stockage_processus._ENVIRONNEMENT
            assert enfant.stdout.ferme and enfant.stderr.ferme
            trace.enfants.append(enfant)
            trace.lectures.append(lectures)
        else:
            assert not lectures and not enfant.attentes
        return resultat

    def terminer(enfant, termine):
        assert stockage_processus._VERROU_LVM.locked()
        residuel = nettoyer(enfant, termine)
        trace.instant = trace.apres.get(len(trace.enfants), trace.instant)
        return residuel

    monkeypatch.setattr(stockage_lvm, "_executer_processus", executer)
    monkeypatch.setattr(stockage_processus, "_nettoyer_processus", terminer)
    yield trace
    assert not stockage_processus._VERROU_LVM.locked()


def _observer_lvm(trace, lancements, *codes):
    sections, diagnostics = stockage_lvm._inventaire_lvm({}, budget=trace.budget)
    assert len(trace.enfants) == lancements and len(codes) == 3
    assert diagnostics == [{"section": "lvm_" + g, "code": c} for g, c in zip(_GENRES, codes) if c]
    for genre, code, taille in zip(_GENRES, codes, (1000, 2000, 200)):
        section = sections["lvm_" + genre]
        if code:
            assert section == {"etat": "indisponible", "ressources": None, "nombre_rejets": 0, "couverture": "inconnue"}
            continue
        assert section["etat"] == "connu" and section["couverture"] == "complete"
        ressource, = section["ressources"]
        total = ressource["capacites"]["capacite_totale_octets"]
        assert total["valeur"] == taille and total["provenance"]["methode"] == genre + "s"
        if genre != "vg":
            lien = relations_par_type(ressource)["appartient_a_vg"]
            assert lien["etat"] == ("non_resolue" if codes[1] else "confirmee")
    return sections


@pytest.mark.parametrize("duree,volume,code", [
    (0, 100, _TEMPS), (0.1, 100, "reserve_nettoyage_insuffisante"), (18, 0, _VOLUME),
])
def test_refus_initial_lvm(simulation_lvm, duree, volume, code):
    t = simulation_lvm
    t.budget = BudgetStockage.creer(duree, capacite=volume, horloge=t.horloge)
    _observer_lvm(t, 0, code, code, code)


@pytest.mark.parametrize("i", range(3))
@pytest.mark.parametrize("cause", ["lecture", "nettoyage", "exact", "tronque"])
def test_interruption_lvm(simulation_lvm, i, cause):
    t = simulation_lvm
    cumul = sum(map(len, t.sorties[:i + 1]))
    acquis = i
    code = _TEMPS
    if cause == "lecture":
        t.budget = BudgetStockage.creer(1, horloge=t.horloge)
        t.pendant[i] = 101
    elif cause == "nettoyage":
        t.apres[i] = 119
        acquis += 1
    else:
        code = _VOLUME
        cumul -= int(cause == "tronque")
        t.budget = BudgetStockage.creer(capacite=cumul, horloge=t.horloge)
    _observer_lvm(t, i + 1, *([None] * acquis + [code] * (3 - acquis)))
    assert t.budget.octets_consommes == cumul
    if cause != "nettoyage":
        assert list(t.lectures[i]) == [10] and len(t.lectures[i][10]) == 1


def test_fenetre_reduite_et_flux_cumules_lvm(simulation_lvm, monkeypatch):
    t = simulation_lvm
    t.erreurs = [b" ", b"  ", b"\n"]
    t.budget = BudgetStockage.creer(0.5, horloge=t.horloge)
    t.budget.consommer(57)
    sections = _observer_lvm(t, 3, None, None, None)
    assert t.budget.octets_consommes == 57 + 4 + sum(map(len, t.sorties))
    assert all(p.attentes == pytest.approx([0.3]) for p in t.enfants)
    t.budget = None
    t.enfants.clear()
    for module in (stockage_processus, stockage_lvm):
        monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=t.horloge))
    assert stockage_lvm._inventaire_lvm({}) == (sections, [])


@pytest.mark.parametrize("cas,code", [
    ("delai", "delai_depasse"), ("json", "structure_invalide"), ("plafond", None),
    ("temoin", "sortie_trop_grande"), ("simultane", "sortie_trop_grande"),
])
def test_poursuite_apres_pvs(simulation_lvm, cas, code):
    t = simulation_lvm
    if cas == "delai":
        t.pendant[0] = 102
    elif cas == "json":
        t.sorties[0] = b'{"report":[],"report":"prive"}'
        t.erreurs[0] = b"prive"
    else:
        t.sorties[0] = t.sorties[0].ljust(1024 * 1024) + (b"" if cas == "plafond" else b"x")
    if cas == "simultane":
        t.budget = BudgetStockage.creer(capacite=len(t.sorties[0]), horloge=t.horloge)
        _observer_lvm(t, 1, code, _VOLUME, _VOLUME)
        assert t.budget.octets_restants == 0
    else:
        _observer_lvm(t, 3, code, None, None)
        assert t.budget.octets_consommes == sum(map(len, t.sorties + t.erreurs))
    if cas in ("temoin", "simultane"):
        assert t.lectures[0][10][-1] == 1


@pytest.mark.parametrize("i", [-1, 0, 1])
@pytest.mark.parametrize("fin", [100, 119])
def test_residuel_prioritaire_lvm(simulation_lvm, simuler_processus_stockage, i, fin):
    t = simulation_lvm
    if i == -1:
        enfant, _, _ = simuler_processus_stockage()
        stockage_processus._PROCESSUS_RESIDUELS["lvm"] = enfant
        t.instant = fin
    else:
        t.residuel = i
        t.apres[i] = fin
    _observer_lvm(t, i + 1, *([None] * (i + 1) + ["processus_residuel"] * (2 - i)))


def test_verrou_lvm_prioritaire(simulation_lvm):
    simulation_lvm.instant = 119
    with stockage_processus._VERROU_LVM:
        _observer_lvm(simulation_lvm, 0, *(["collecte_lvm_en_cours"] * 3))


def test_rejet_partiel_et_expiration_lvm(simulation_lvm):
    t = simulation_lvm
    t.sorties[1] = _rapport("vg", vg_lvm(), {})
    t.apres[1] = 118
    sections, diagnostics = stockage_lvm._inventaire_lvm({}, budget=t.budget)
    assert sections["lvm_vg"]["couverture"] == "limitee"
    pv, = sections["lvm_pv"]["ressources"]
    assert relations_par_type(pv)["appartient_a_vg"]["etat"] == "confirmee"
    assert diagnostics == [{"section": "lvm_vg", "code": "couverture_limitee"},
                           {"section": "lvm_vg", "code": "lignes_rejetees", "nombre": 1},
                           {"section": "lvm_lv", "code": _TEMPS}]


def test_delai_unitaire_masque_expiration_lvm(simulation_lvm):
    t = simulation_lvm
    t.pendant[0] = 118
    _observer_lvm(t, 1, "delai_depasse", _TEMPS, _TEMPS)
    assert t.budget.octets_consommes == len(t.sorties[0])


@pytest.mark.parametrize("nombre", [1, 2])
def test_volume_epuise_entre_rapports_lvm(simulation_lvm, monkeypatch, nombre):
    t = simulation_lvm
    lire = stockage_lvm._lire_rapport_lvm

    def rapport(genre, *, budget):
        resultat = lire(genre, budget=budget)
        if genre == _GENRES[nombre - 1]:
            # Injection d'un débit externe après validation complète du rapport.
            budget.consommer(budget.octets_restants)
        return resultat

    monkeypatch.setattr(stockage_lvm, "_lire_rapport_lvm", rapport)
    _observer_lvm(t, nombre, *([None] * nombre + [_VOLUME] * (3 - nombre)))
