import io
import json
import math
import os
import signal
import stat
from types import SimpleNamespace

import pytest

from labpilot.stockage.linux import stockage_montages
from labpilot.stockage import stockage_processus
from labpilot.stockage.stockage_budget import BudgetStockage


pytestmark = pytest.mark.usefixtures("interdire_commandes_stockage")


def montage(identifiant=42, parent=42, appareil="8:0", cible="/", type_fs="ext4", racine="/", source="/dev/sda"):
    return {"id": identifiant, "parent": parent, "maj:min": appareil, "target": cible,
            "fstype": type_fs, "fsroot": racine, "source": source}


def compteurs_fs(**surcharges):
    return {"f_blocks": 100, "f_frsize": 4096, "f_bfree": 70, "f_bavail": 60,
            "f_files": 1000, "f_ffree": 800, "f_favail": 700, **surcharges}


def test_findmnt_commande_fixe_et_donnees_de_l_espace_de_noms(simuler_processus_stockage):
    processus, appels, _ = simuler_processus_stockage(b'{"filesystems":[]}')
    assert stockage_montages._collecter_findmnt() == ([], None)
    arguments, options = appels[0]
    assert arguments == (("/usr/bin/findmnt", "--kernel", "--json", "--list", "--output",
                          "ID,PARENT,MAJ:MIN,SOURCE,TARGET,FSTYPE,FSROOT"),)
    assert not options["shell"] and options["start_new_session"]
    assert options["env"] == {"LC_ALL": "C", "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}
    assert processus.verifications_groupe == [processus.pid]


def test_capacites_inodes_taux_et_bind_mount_sans_double_comptage(simuler_montages_stockage, donnees_stockage):
    appels = []

    def sonde(cible, echeance, *, budget):
        appels.append(cible["id"])
        return compteurs_fs(f_frsize=2**53 + 1), None

    lignes = [montage(), montage(43, 42, cible="/alias", racine="/data", source="/dev/sda[/data]")]
    resultat = simuler_montages_stockage(lignes, sonde=sonde)
    assert resultat["statut"] == "complete"
    assert appels == ["42"]
    fs, = donnees_stockage.index_section(resultat, "systemes_fichiers").values()
    assert set(donnees_stockage.index_section(resultat, "montages")) == {"42", "43"}
    assert "capacite_physique_octets" not in fs["capacites"]
    assert {nom: info["valeur"] for nom, info in fs["capacites"].items()} == {
        "capacite_totale_octets": str(100 * (2**53 + 1)),
        "capacite_utilisee_octets": str(30 * (2**53 + 1)),
        "capacite_disponible_octets": str(60 * (2**53 + 1)),
    }
    assert {nom: info["valeur"] for nom, info in fs["metriques"].items()} == {
        "espace_libre_non_disponible_octets": str(10 * (2**53 + 1)),
        "inodes_totaux": "1000", "inodes_utilises": "200", "inodes_disponibles": "700",
    }
    assert fs["occupation"]["utilisation_reelle"]["valeur"] == 3000
    assert fs["relations"]["valeur"][0]["cible"]["identifiant_natif"] == "8:0"
    alias = donnees_stockage.index_section(resultat, "montages")["43"]
    assert alias["capacites"] == {} and alias["attributs"]["point_montage_local"]["valeur"] == "/alias"
    assert {r["type"]: r["cible"]["identifiant_natif"] for r in donnees_stockage.liens(alias)} == {
        "monte": "bloc-8:0", "parent_montage": "42",
    }


@pytest.mark.parametrize("type_fs,type_attendu", [
    ("nfs", "distant"), ("nfs4", "distant"), ("cifs", "distant"), ("smb", "distant"),
    ("smb3", "distant"), ("fuse.sshfs", "virtuel"), ("fuseblk", "virtuel"),
    ("autofs", "virtuel"), ("tmpfs", "virtuel"), ("nouveau_fs", None),
])
def test_montages_non_eligibles_sans_exposer_la_source(simuler_montages_stockage, donnees_stockage, type_fs, type_attendu):
    secret = "serveur-prive:/export-prive"
    resultat = simuler_montages_stockage([montage(type_fs=type_fs, source=secret)])
    fs, = donnees_stockage.index_section(resultat, "systemes_fichiers").values()
    observe, = donnees_stockage.index_section(resultat, "montages").values()
    assert fs["identite"]["type_ressource"] == (f"systeme_fichiers_{type_attendu}" if type_attendu else "systeme_fichiers")
    assert fs["capacites"]["capacite_totale_octets"] == {
        "etat": "non_applicable" if type_attendu else "inconnu", "valeur": None,
    }
    assert observe["disponibilite"]["etat"] == "non_demande"
    assert observe["attributs"]["point_montage_local"]["valeur"] is None
    assert secret not in json.dumps(resultat)
    assert resultat["statut"] == ("complete" if type_attendu else "partielle")


def test_meme_majeur_mineur_ne_prouve_pas_un_fs_commun(simuler_montages_stockage, donnees_stockage):
    lignes = [montage(type_fs="tmpfs", appareil="0:2", source="tmpfs"),
              montage(43, 42, "0:2", "/autre", "tmpfs", source="tmpfs")]
    resultat = simuler_montages_stockage(lignes)
    assert set(donnees_stockage.index_section(resultat, "systemes_fichiers")) == {"montage-42", "montage-43"}


@pytest.mark.parametrize("lignes", [
    [montage(source="/dev/sdb")], [montage(racine=None)], [montage(cible="/a/../b")],
    [montage(41, 41, "0:3", "/auto", "autofs", source="systemd"), montage(42, 41, cible="/auto/local")],
    [montage(41, 41, cible="/superpose"), montage(42, 41, cible="/superpose")],
])
def test_preuve_insuffisante_exclut_la_sonde(simuler_montages_stockage, donnees_stockage, lignes):
    resultat = simuler_montages_stockage(lignes)
    assert "mesure_locale_non_etablie" in donnees_stockage.codes(resultat)
    locaux = [ressource for ressource in donnees_stockage.index_section(resultat, "systemes_fichiers").values()
              if ressource["identite"]["type_ressource"] == "systeme_fichiers_local"]
    assert locaux
    for ressource in locaux:
        assert ressource["capacites"]["capacite_totale_octets"] == {"etat": "inconnu", "valeur": None}
        assert ressource["metriques"]["inodes_totaux"]["etat"] == "inconnu"
        assert ressource["occupation"]["utilisation_reelle"]["etat"] == "inconnu"


def test_systeme_local_exclu_explicitement_par_la_politique(simuler_montages_stockage, donnees_stockage):
    resultat = simuler_montages_stockage([montage(type_fs="zfs")])
    fs, = donnees_stockage.index_section(resultat, "systemes_fichiers").values()
    assert fs["identite"]["type_ressource"] == "systeme_fichiers_local"
    assert fs["capacites"]["capacite_totale_octets"] == {"etat": "non_applicable", "valeur": None}
    assert fs["metriques"]["inodes_totaux"]["etat"] == "non_applicable"
    assert "mesure_locale_non_etablie" not in donnees_stockage.codes(resultat)


def test_contradictions_et_parent_non_resolu_conservent_inventaire(simuler_montages_stockage, donnees_stockage):
    lignes = [montage(40, 40, cible="/un"), montage(40, 40, cible="/deux"), montage(42, 40)]
    resultat = simuler_montages_stockage(lignes)
    montages = donnees_stockage.index_section(resultat, "montages")
    assert set(montages) == {"42"}
    parent = next(relation for relation in donnees_stockage.liens(montages["42"]) if relation["type"] == "parent_montage")
    assert parent["etat"] == "non_resolue" and parent["cible"] == {"reference_native": "40"}
    assert {"relation_non_resolue", "montages_contradictoires", "lignes_rejetees", "couverture_limitee"} <= donnees_stockage.codes(resultat)


@pytest.mark.parametrize("surcharges,capacite,inodes,diagnostic", [
    ({"f_bavail": -1}, None, "1000", "compteurs_capacite_invalides"),
    ({"f_bfree": 101}, None, "1000", "compteurs_capacite_invalides"),
    ({"f_frsize": 0}, None, "1000", "compteurs_capacite_invalides"),
    ({"f_ffree": 1001}, "409600", None, "compteurs_inodes_invalides"),
    ({"f_files": None}, "409600", None, "compteurs_inodes_invalides"),
    ({"f_files": 0, "f_ffree": 0, "f_favail": 0}, "409600", "0", None),
])
def test_validite_des_compteurs_et_conservation_partielle(simuler_montages_stockage, donnees_stockage, surcharges, capacite, inodes, diagnostic):
    resultat = simuler_montages_stockage([montage()], sonde=lambda *_, budget: (compteurs_fs(**surcharges), None))
    fs, = donnees_stockage.index_section(resultat, "systemes_fichiers").values()
    assert fs["capacites"]["capacite_totale_octets"]["valeur"] == capacite
    assert fs["metriques"]["inodes_totaux"]["valeur"] == inodes
    assert (resultat["statut"], diagnostic in donnees_stockage.codes(resultat)) == (("complete", False) if diagnostic is None else ("partielle", True))


@pytest.mark.parametrize("code", ["mesure_montage_divergent", "mesure_permissions_insuffisantes", "mesure_delai_depasse"])
def test_echec_de_mesure_conserve_le_montage(simuler_montages_stockage, donnees_stockage, code):
    resultat = simuler_montages_stockage([montage()], sonde=lambda *_, budget: (None, code))
    assert code in donnees_stockage.codes(resultat) and resultat["statut"] == "partielle"
    fs, = donnees_stockage.index_section(resultat, "systemes_fichiers").values()
    assert fs["capacites"]["capacite_totale_octets"] == {"etat": "indisponible", "valeur": None}
    assert donnees_stockage.index_section(resultat, "montages")["42"]["disponibilite"]["etat"] == "non_demande"


def test_plafond_du_nombre_de_mesures(monkeypatch):
    mesurees = []
    groupes = {f"bloc-{index:02}": {"candidats": [{"id": str(index), "racine": "/"}]}
               for index in range(1, 15)}
    monkeypatch.setattr(stockage_montages, "time", SimpleNamespace(monotonic=lambda: 10.0))

    def sonde(cible, echeance):
        assert echeance == 10.5
        mesurees.append(cible["id"])
        return compteurs_fs(), None

    monkeypatch.setattr(stockage_montages, "_mesurer_montage", sonde)
    mesures = stockage_montages._mesures_systemes(groupes)
    assert len(mesurees) == 12
    assert mesures["bloc-13"] == mesures["bloc-14"] == (None, "mesure_budget_epuise")


def test_budget_cumule_reserve_le_nettoyage(monkeypatch):
    horloge = SimpleNamespace(instant=10.0)
    groupes = {str(index): {"candidats": [{"id": str(index), "racine": "/"}]} for index in range(6)}
    monkeypatch.setattr(stockage_montages, "time", SimpleNamespace(monotonic=lambda: horloge.instant))

    def sonde(cible, echeance):
        assert echeance == horloge.instant + 0.5
        horloge.instant += 0.7
        return None, "mesure_delai_depasse"

    monkeypatch.setattr(stockage_montages, "_mesurer_montage", sonde)
    mesures = stockage_montages._mesures_systemes(groupes)
    assert [code for _, code in mesures.values()] == ["mesure_delai_depasse"] * 4 + ["mesure_budget_epuise"] * 2
    assert horloge.instant < 13.0


def test_processus_de_mesure_residuel_suspend_la_famille(simuler_processus_stockage):
    processus, appels, _ = simuler_processus_stockage(bloque=True)
    groupes = {str(index): {"candidats": [{"id": str(index), "parent": "42", "appareil": "8:0",
                                         "racine": "/", "cible": "/local", "type_fs": "ext4"}]}
               for index in (42, 43)}
    mesures = stockage_montages._mesures_systemes(groupes)
    assert mesures == {"42": (None, "mesure_delai_depasse"), "43": (None, "mesure_processus_residuel")}
    assert len(appels) == 1 and processus.attentes[-1] == 0.2
    assert processus.signaux_groupe == [(processus.pid, signal.SIGKILL)]
    assert appels[0][0][0][1:5] == ("-I", "-S", "-c", stockage_montages._SONDE_FSTATVFS)
    assert appels[0][1]["start_new_session"] is True
    assert stockage_montages._mesures_systemes(groupes)["42"] == (None, "mesure_processus_residuel")
    assert len(appels) == 1


@pytest.mark.parametrize("phase,code,ouverts,mesuree", [
    ("stable", None, ["/", "point local", "sous"], True),
    ("avant", 3, [], False), ("automount", 3, [], False),
    ("lien_intermediaire", 3, ["/", "point local"], False),
    ("transition_inattendue", 3, ["/", "point local"], False),
    ("appareil_inattendu", 3, ["/", "point local"], False),
    ("lien_final", 3, ["/", "point local", "sous"], False),
    ("fd_final", 3, ["/", "point local", "sous"], False),
    ("apres", 3, ["/", "point local", "sous"], True),
])
def test_protocole_enfant_verifie_avant_et_apres_la_mesure(phase, code, ouverts, mesuree):
    ouvertures, fermetures, mesures = [], [], []
    journal = (b"40 39 0:40 / / rw - overlay overlay rw\n"
               b"41 40 8:16 / /point\\040local rw - ext4 /dev/sdb rw\n"
               b"42 41 8:0 / /point\\040local/sous rw - ext4 /dev/sda rw\n")
    appels_table = 0

    def ouvrir_fichier(chemin, mode):
        nonlocal appels_table
        assert mode == "rb"
        if chemin == "/proc/self/mountinfo":
            appels_table += 1
            divergent = phase == "avant" or (phase == "apres" and appels_table == 3)
            table = journal.replace(b"ext4 /dev/sda", b"nfs /dev/sda") if divergent else journal
            if phase == "automount":
                table = table.replace(b"ext4 /dev/sdb", b"autofs /dev/sdb")
            return io.BytesIO(table)
        fd = int(chemin.removeprefix("/proc/self/fdinfo/"))
        identifiant = {17: 40, 18: 41, 19: 42}[fd]
        if (phase, fd) in {("transition_inattendue", 18), ("fd_final", 19)}:
            identifiant = 99
        return io.BytesIO(f"mnt_id:\t{identifiant}\n".encode())

    def ouvrir_cible(chemin, flags, *, dir_fd=None):
        options = os.O_PATH | os.O_CLOEXEC | os.O_NOFOLLOW
        attendu = {"/": (17, None, options | os.O_DIRECTORY),
                   "point local": (18, 17, options | os.O_DIRECTORY), "sous": (19, 18, options)}
        fd, parent, attendus = attendu[chemin]
        assert (dir_fd, flags) == (parent, attendus)
        ouvertures.append(chemin)
        return fd

    def etat_fd(fd):
        lien = (phase, fd) in {("lien_intermediaire", 18), ("lien_final", 19)}
        appareil = {17: (0, 40), 18: (8, 16), 19: (8, 0)}[fd]
        if phase == "appareil_inattendu" and fd == 18:
            appareil = (8, 99)
        return SimpleNamespace(st_dev=os.makedev(*appareil), st_mode=stat.S_IFLNK if lien else stat.S_IFDIR)

    def mesurer(fd):
        assert fd == 19
        mesures.append(fd)
        return SimpleNamespace(**compteurs_fs())

    systeme = SimpleNamespace(O_PATH=os.O_PATH, O_CLOEXEC=os.O_CLOEXEC, O_NOFOLLOW=os.O_NOFOLLOW,
                              O_DIRECTORY=os.O_DIRECTORY, fsencode=os.fsencode, open=ouvrir_cible,
                              close=fermetures.append, major=os.major, minor=os.minor,
                              fstat=etat_fd, fstatvfs=mesurer)
    systeme_python = SimpleNamespace(argv=["-c", "42", "41", "8:0", "/", "/point local/sous", "ext4"],
                                    exit=lambda statut: (_ for _ in ()).throw(SystemExit(statut)))
    import_standard = __import__

    def importer(nom, *args):
        if nom in {"os", "sys"}:
            return systeme if nom == "os" else systeme_python
        return import_standard(nom, *args)

    sorties = []
    contexte = {"__builtins__": {**vars(__import__("builtins")), "__import__": importer,
                                  "open": ouvrir_fichier, "print": sorties.append}}
    if code is None:
        exec(stockage_montages._SONDE_FSTATVFS, contexte)
        assert json.loads(sorties[0]) == compteurs_fs()
    else:
        with pytest.raises(SystemExit) as erreur:
            exec(stockage_montages._SONDE_FSTATVFS, contexte)
        assert erreur.value.code == code and not sorties
    assert ouvertures == ouverts and fermetures == list(range(17, 17 + len(ouverts)))
    assert bool(mesures) == mesuree


def test_cycle_des_parents_exclut_la_mesure(simuler_montages_stockage, donnees_stockage):
    resultat = simuler_montages_stockage([montage(42, 43, cible="/a"), montage(43, 42, cible="/b")])
    assert {"relation_non_resolue", "mesure_locale_non_etablie"} <= donnees_stockage.codes(resultat)
    for ressource in donnees_stockage.index_section(resultat, "montages").values():
        parent = next(relation for relation in donnees_stockage.liens(ressource) if relation["type"] == "parent_montage")
        assert parent["etat"] == "non_resolue"


_RAPPORT = json.dumps(compteurs_fs()).encode()


def _vue(nombre=1):
    lignes, blocs = [], {}
    for i in range(nombre):
        nom, appareil = f"sd{i}", f"8:{i}"
        lignes.append(montage(42 + i, appareil=appareil, cible=f"/m{i}" if i else "/", source=f"/dev/{nom}"))
        blocs[appareil] = {"identite": {"identifiant_natif": appareil}, "attributs": {"nom": {"valeur": nom}}}
    return blocs, json.dumps({"filesystems": lignes}).encode()


@pytest.fixture
def simulation(monkeypatch, simuler_processus_stockage):
    trace = SimpleNamespace(instant=0.0, appels=[], enfants=[], lectures=[], apres={}, pendant={})
    trace.horloge = lambda: trace.instant
    trace.budget = BudgetStockage.creer(horloge=trace.horloge)
    lancer = stockage_processus._executer_processus
    nettoyer = stockage_processus._nettoyer_processus

    def executer(famille, chemins, arguments, echeance, *args, **options):
        assert options.get("budget") is trace.budget
        assert echeance == pytest.approx(trace.instant + (2 if famille == "findmnt" else 0.5))
        indice = len(trace.appels)
        enfant, appels, lectures = simuler_processus_stockage(**trace.rapports[indice])
        if indice in trace.pendant:
            lire = stockage_processus.os.read

            def avancer(fd, taille):
                bloc = lire(fd, taille)
                trace.instant = trace.pendant[indice]
                return bloc

            monkeypatch.setattr(stockage_processus.os, "read", avancer)
        resultat = lancer(famille, chemins, arguments, echeance, *args, **options)
        if appels:
            trace.appels.append(famille)
            trace.enfants.append(enfant)
            trace.lectures.append(lectures)
        else:
            assert not lectures and not enfant.attentes
        return resultat

    def terminer(enfant, termine):
        residuel = nettoyer(enfant, termine)
        trace.instant = trace.apres.get(len(trace.appels), trace.instant)
        return residuel

    monkeypatch.setattr(stockage_processus, "_nettoyer_processus", terminer)
    monkeypatch.setattr(stockage_processus, "_executer_processus", executer)
    monkeypatch.setattr(stockage_montages, "_executer_processus", executer)
    monkeypatch.setattr(stockage_montages, "time", SimpleNamespace(monotonic=trace.horloge))
    return trace


def _observer(trace, blocs, *rapports):
    trace.rapports = [r if isinstance(r, dict) else {"stdout": r} for r in rapports]
    sections, diagnostics = stockage_montages._inventaire_montages(blocs, budget=trace.budget)
    assert not stockage_processus._VERROU_FINDMNT.locked() and not stockage_processus._VERROU_MESURES.locked()
    assert all(p.stdout.ferme and p.stderr.ferme for p in trace.enfants)
    return sections, diagnostics


@pytest.mark.parametrize("duree,volume,sortie,code", [
    (0, 100, b"", "budget_global_temps_epuise"), (0.2, 100, b"", "reserve_nettoyage_insuffisante"),
    (18, 0, b"", "budget_global_volume_epuise"), (18, 2, b"{}", "budget_global_volume_epuise"),
    (18, 100, b"prive", "structure_invalide"),
])
def test_findmnt_indisponible(simulation, duree, volume, sortie, code):
    simulation.budget = BudgetStockage.creer(duree, capacite=volume, horloge=simulation.horloge)
    sections, diagnostics = _observer(simulation, {}, sortie)
    assert diagnostics == [{"section": nom, "code": code} for nom in ("montages", "systemes_fichiers")]
    assert all(s["etat"] == "indisponible" and s["ressources"] is None and s["couverture"] == "inconnue"
               for s in sections.values())
    assert len(simulation.appels) == bool(sortie)
    assert simulation.budget.octets_consommes == len(sortie)


@pytest.mark.parametrize("duree,admis", [
    (math.nextafter(0.7, 0), False), (0.7, True), (math.nextafter(0.7, math.inf), True),
])
def test_frontiere_sonde(simulation, duree, admis):
    blocs, table = _vue()
    simulation.budget = BudgetStockage.creer(duree, horloge=simulation.horloge)
    sections, diagnostics = _observer(simulation, blocs, table, _RAPPORT)
    assert sections["montages"]["couverture"] == "complete"
    if admis:
        assert not diagnostics and simulation.enfants[1].attentes == pytest.approx([0.5])
    else:
        assert simulation.appels == ["findmnt"] and diagnostics[0]["code"] == "budget_global_temps_epuise"


@pytest.mark.parametrize("duree,fin,code", [
    (18, 3.1, "mesure_budget_epuise"), (18, 2.9, "mesure_reserve_insuffisante"),
    (18, 2.5, "mesure_budget_epuise"), (3, 2.9, "reserve_nettoyage_insuffisante"),
    (3, 3.1, "budget_global_temps_epuise"), (2, 1.9, "reserve_nettoyage_insuffisante"),
    (2, 2.1, "budget_global_temps_epuise"),
])
def test_mesures_conservees(simulation, duree, fin, code):
    blocs, table = _vue(3)
    simulation.budget = BudgetStockage.creer(duree, horloge=simulation.horloge)
    simulation.apres[2] = fin
    sections, diagnostics = _observer(simulation, blocs, table, _RAPPORT, _RAPPORT)
    assert len(sections["montages"]["ressources"]) == 3
    a, b, c = sections["systemes_fichiers"]["ressources"]
    for fs in (a, b):
        total = fs["capacites"]["capacite_totale_octets"]
        assert total["valeur"] == 409600 and total["provenance"]["methode"] == "fstatvfs"
        assert fs["metriques"]["inodes_totaux"]["valeur"] == 1000
    assert diagnostics == [{"section": "systemes_fichiers", "code": code, "ressource": c["identite"]}]
    assert all(info == {"etat": "indisponible", "valeur": None}
               for groupe in ("capacites", "metriques") for info in c[groupe].values())
    assert simulation.budget.octets_consommes == len(table) + 2 * len(_RAPPORT)
    if duree == 18:
        simulation.rapports.append({"stdout": b'{"filesystems":[]}'})
        assert stockage_montages._collecter_findmnt(budget=simulation.budget) == ([], None)


@pytest.mark.parametrize("reste,sortie,erreur,code", [
    (0, b"", b"", "budget_global_volume_epuise"),
    (4, b"prive", b"", "budget_global_volume_epuise"),
    (4096, _RAPPORT.ljust(4096), b"", "budget_global_volume_epuise"),
    (4097, _RAPPORT.ljust(4096), b"", None),
    (4097, b"x" * 4096, b"prive", "mesure_echec"),
    (5000, b"prive", b"erreur", "mesure_echec"),
])
def test_volume_partage(simulation, reste, sortie, erreur, code):
    blocs, table = _vue()
    simulation.budget = BudgetStockage.creer(capacite=1 + len(table) + reste, horloge=simulation.horloge)
    simulation.budget.consommer(1)
    sections, diagnostics = _observer(simulation, blocs, table, {"stdout": sortie, "stderr": erreur})
    acquis = min(reste, len(sortie) + len(erreur), 4097)
    assert simulation.budget.octets_consommes == 1 + len(table) + acquis
    if reste == 0:
        assert diagnostics == [{"section": nom, "code": code} for nom in ("montages", "systemes_fichiers")]
        assert sections["montages"]["ressources"] is None and simulation.appels == ["findmnt"]
    else:
        assert [d["code"] for d in diagnostics] == ([code] if code else [])
    assert "prive" not in repr(diagnostics)
    if reste in (4, 4096):
        assert simulation.lectures[1] == {10: [reste]}


def test_volume_epuise_entre_sondes(simulation):
    blocs, table = _vue(3)
    capacite = len(table) + len(_RAPPORT) + 4097
    simulation.budget = BudgetStockage.creer(capacite=capacite, horloge=simulation.horloge)
    sections, diagnostics = _observer(simulation, blocs, table, _RAPPORT, b"x" * 4098)
    assert simulation.appels == ["findmnt", "fstatvfs", "fstatvfs"]
    assert simulation.budget.octets_restants == 0
    assert [d["code"] for d in diagnostics] == ["mesure_echec", "budget_global_volume_epuise"]
    assert sections["systemes_fichiers"]["ressources"][0]["metriques"]["inodes_totaux"]["valeur"] == 1000


def test_findmnt_termine_avant_expiration(simulation):
    blocs, table = _vue()
    simulation.apres[0] = 19
    sections, diagnostics = _observer(simulation, blocs, table)
    assert simulation.appels == ["findmnt"] and sections["montages"]["ressources"]
    fs, = sections["systemes_fichiers"]["ressources"]
    assert fs["metriques"]["inodes_totaux"] == {"etat": "indisponible", "valeur": None}
    assert diagnostics[0]["code"] == "budget_global_temps_epuise"


def test_expiration_pendant_lecture_sonde(simulation):
    blocs, table = _vue()
    simulation.pendant[1] = 0.5
    sections, diagnostics = _observer(simulation, blocs, table, _RAPPORT)
    assert diagnostics[0]["code"] == "mesure_delai_depasse"
    assert simulation.budget.octets_consommes == len(table) + len(_RAPPORT)
    assert sections["systemes_fichiers"]["ressources"][0]["metriques"]["inodes_totaux"]["valeur"] is None
    assert simulation.enfants[1].attentes == [0.2]


def test_quota_et_identite_avec_sans_budget(simulation, monkeypatch):
    blocs, table = _vue(13)
    resultat = _observer(simulation, blocs, table, *([_RAPPORT] * 12))
    assert simulation.appels == ["findmnt"] + ["fstatvfs"] * 12
    assert [d["code"] for d in resultat[1]] == ["mesure_budget_epuise"]
    simulation.budget = None
    monkeypatch.setattr(stockage_processus, "time", SimpleNamespace(monotonic=simulation.horloge))
    simulation.appels.clear()
    assert _observer(simulation, blocs, table, *([_RAPPORT] * 12)) == resultat


@pytest.mark.parametrize("genre", ["nfs", "fuse", "autofs", "tmpfs"])
def test_exclusions_avec_budget(simulation, genre):
    table = json.dumps({"filesystems": [montage(type_fs=genre, source="prive:/partage")]}).encode()
    resultat = _observer(simulation, {}, table)
    assert simulation.appels == ["findmnt"] and "prive" not in repr(resultat)


@pytest.mark.parametrize("famille", ["findmnt", "fstatvfs"])
def test_verrous_et_residuels_avec_budget(simulation, famille):
    blocs, table = _vue()
    inventaire = famille == "findmnt"
    verrou = stockage_processus._VERROU_FINDMNT if inventaire else stockage_processus._VERROU_MESURES
    with verrou:
        if inventaire:
            _, diagnostics = stockage_montages._inventaire_montages(blocs, budget=simulation.budget)
            assert diagnostics[0]["code"] == "collecte_findmnt_en_cours"
        else:
            groupes = {"a": {"candidats": [{"racine": "/", "id": "42"}]}}
            assert stockage_montages._mesures_systemes(groupes, budget=simulation.budget)["a"][1] == "mesures_en_cours"
    bloque = {"bloque": True, "delai_flux": True}
    rapports = [bloque] if inventaire else [table, bloque]
    _observer(simulation, blocs, *rapports)
    assert stockage_processus._PROCESSUS_RESIDUELS[famille] is simulation.enfants[-1]
    simulation.appels.clear()
    _, diagnostics = _observer(simulation, blocs, table)
    assert diagnostics[0]["code"] == ("processus_findmnt_residuel" if inventaire else "mesure_processus_residuel")


def test_avertissement_findmnt_interdit_la_sonde(simulation):
    blocs, table = _vue()
    sections, diagnostics = _observer(simulation, blocs, {"stdout": table, "stderr": b"prive"})
    assert simulation.budget.octets_consommes == len(table) + 5
    assert simulation.appels == ["findmnt"] and "prive" not in repr(diagnostics)
    assert sections["montages"]["couverture"] == "inconnue"
    assert "avertissement_findmnt" in {d["code"] for d in diagnostics}


@pytest.mark.parametrize("instant,admis", [
    (math.nextafter(2.3, 0), True), (2.3, True), (math.nextafter(2.3, math.inf), False),
])
def test_frontiere_locale(simulation, instant, admis):
    blocs, table = _vue(2)
    simulation.apres[1] = instant
    _, diagnostics = _observer(simulation, blocs, table, _RAPPORT, _RAPPORT)
    assert simulation.appels.count("fstatvfs") == (2 if admis else 1)
    assert [d["code"] for d in diagnostics] == ([] if admis else ["mesure_budget_epuise"])
