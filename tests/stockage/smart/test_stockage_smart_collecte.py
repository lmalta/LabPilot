"""Collecte SMART ATA avec superviseur réel et périphériques/processus simulés."""

import json
from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest

from labpilot.stockage import stockage_processus as superviseur
from labpilot.stockage.smart import stockage_smart_collecte as collecte
from labpilot.stockage.smart.stockage_smart import identifier_smart
from labpilot.stockage.smart.stockage_smart_rapport import BitsSmart, CodeSmart, interpreter_rapport
from tests.stockage.smart.test_stockage_smart import _BLOC, _DISKSEQ, ata, interdire_acces_reels


_VERSION = ("-j", "-V")
_ATA = ("-j", "-q", "noserial", "-i", "-H", "-A", "-b", "exit", "-n", "standby,3,5", "-d", "ata", "/dev/sda")
_HOTE_PHYSIQUE = {
    "/proc/cpuinfo": b"processor : 0\nflags : fpu vmx\n",
    "/sys/class/dmi/id/sys_vendor": b"Fabricant fictif\n",
    "/sys/class/dmi/id/product_name": b"Machine fictive\n",
}


def enveloppe(arguments, retour=0, **champs):
    return {
        "json_format_version": [1, 0],
        "smartctl": {"version": [7, 5], "pre_release": False, "exit_status": retour, "argv": ["smartctl", *arguments]},
        **champs,
    }


def rapport(retour=0, *, arguments=_ATA, **champs):
    doc = enveloppe(arguments, retour)
    doc.update({
        "device": {"name": arguments[-1], "type": "ata", "protocol": "ATA"},
        "power_mode": {"ata_value": 255, "name": "ACTIVE or IDLE"},
        **champs,
    })
    return doc


def json_octets(doc):
    return json.dumps(doc).encode()


@pytest.fixture
def identite(ata):
    resultat = identifier_smart(_BLOC, acces=ata)
    assert resultat.identite is not None
    return resultat.identite


@pytest.fixture
def simuler_commandes(monkeypatch, simuler_processus_stockage, interdire_commandes_stockage):
    """Le vrai superviseur ouvre des flux simulés distincts à chaque commande."""
    horloge = SimpleNamespace(temps=100.0)
    monkeypatch.setattr(collecte, "monotonic", lambda: horloge.temps)
    monkeypatch.setattr(superviseur, "time", SimpleNamespace(monotonic=lambda: horloge.temps))

    def installer(reponses, *, executable_present="/usr/bin/smartctl"):
        reponses = iter(reponses)
        appels, processus, recherches, echeances = [], [], [], []
        executer = superviseur._executer_processus

        def mesurer(famille, executables, arguments, echeance, **options):
            assert famille == "smart"
            echeances.append((horloge.temps, echeance))
            return executer(famille, executables, arguments, echeance, **options)

        def lancer(arguments, **options):
            executable, *arguments = arguments
            recherches.append(executable)
            if executable != executable_present:
                raise FileNotFoundError("chemin-fictif-interne")
            reponse = next(reponses, None)
            assert reponse is not None, "Aucun processus supplémentaire n’est autorisé."
            parametres = dict(reponse)
            duree = parametres.pop("duree", 0)
            avant_retour = parametres.pop("avant_retour", lambda: None)
            if "document" in parametres:
                parametres["stdout"] = json_octets(parametres.pop("document"))
            enfant, _, _ = simuler_processus_stockage(**parametres)
            processus.append(enfant)
            appels.append((executable, tuple(arguments), options))
            attendre = enfant.wait

            def attendre_simule(*, timeout):
                horloge.temps += duree
                avant_retour()
                return attendre(timeout=timeout)

            enfant.wait = attendre_simule
            monkeypatch.setattr(superviseur.subprocess, "Popen", lancer)
            return enfant

        monkeypatch.setattr(superviseur, "_executer_processus", mesurer)
        monkeypatch.setattr(superviseur.subprocess, "Popen", lancer)
        return SimpleNamespace(appels=appels, processus=processus, recherches=recherches, echeances=echeances, horloge=horloge)

    return installer


@pytest.fixture
def lancer_collecte(ata, identite):
    def lancer(*, identites=(identite,), indices=None, attestation=True, echeance=None):
        valeurs = _HOTE_PHYSIQUE if indices is None else indices

        def lire(chemin, limite):
            valeur = valeurs.get(chemin)
            if callable(valeur):
                valeur = valeur()
            if isinstance(valeur, OSError):
                raise valeur
            return valeur

        return collecte.collecter_smart_ata(
            identites, acces_sysfs=ata, lire_indice_hote=lire, attestation_physique=attestation,
            echeance_globale=echeance,
        )

    return lancer


@pytest.mark.parametrize("indices,attestation,code", [
    ({**_HOTE_PHYSIQUE, "/proc/cpuinfo": b"processor : 0\nflags : fpu hypervisor\n"}, True, "hote_virtualise"),
    ({**_HOTE_PHYSIQUE, "/sys/class/dmi/id/product_name": b"QEMU Standard PC"}, True, "hote_virtualise"),
    ({**_HOTE_PHYSIQUE, "/sys/hypervisor/type": b"xen\n"}, True, "hote_virtualise"),
    ({**_HOTE_PHYSIQUE, "/.dockerenv": b""}, True, "hote_virtualise"),
    (_HOTE_PHYSIQUE, False, "hote_indetermine"),
    ({"/proc/cpuinfo": b"fpu"}, True, "hote_indetermine"),
    ({**_HOTE_PHYSIQUE, "/run/systemd/container": PermissionError("MARQUEUR")}, True, "hote_indetermine"),
    ({**_HOTE_PHYSIQUE, "/proc/cpuinfo": b"x" * (256 * 1024 + 1)}, True, "hote_indetermine"),
    ({**_HOTE_PHYSIQUE, "/proc/cpuinfo": b"processor : 0\nflags : fpu\nprocessor : 1\n"}, True,
     "hote_indetermine"),
])
def test_contexte_hote_bloque_avant_toute_commande(simuler_commandes, lancer_collecte, indices, attestation, code, ata):
    trace = simuler_commandes([])
    ata.appels.clear()
    resultat = lancer_collecte(indices=indices, attestation=attestation)
    assert resultat.code == code and not resultat.lectures
    assert trace.recherches == [] and ata.appels == []
    assert "MARQUEUR" not in repr(resultat)


def test_absence_outil_sans_recherche_hors_repertoires_systeme(simuler_commandes, lancer_collecte):
    trace = simuler_commandes([], executable_present=None)
    assert lancer_collecte().code == "outil_absent"
    assert trace.recherches == [f"{rep}/smartctl" for rep in superviseur._REPERTOIRES_SYSTEME]


@pytest.mark.parametrize("version,pre_release", [([7, 4], False), ([7, 5, 1], False), ([8, 0], False), ([7, 5], True)])
def test_version_non_compatible_sans_lancer_sur_disque(simuler_commandes, lancer_collecte, version, pre_release):
    document = enveloppe(_VERSION)
    document["smartctl"].update(version=version, pre_release=pre_release)
    trace = simuler_commandes([{"document": document}])
    assert lancer_collecte().code == "version_incompatible"
    assert [arguments for _, arguments, _ in trace.appels] == [_VERSION]


def test_commande_fixe_version_et_disque_avec_le_meme_executable(simuler_commandes, lancer_collecte, ata):
    trace = simuler_commandes(
        [{"document": enveloppe(_VERSION)}, {"document": rapport(temperature={"current": 23})}],
        executable_present="/usr/sbin/smartctl",
    )
    ata.appels.clear()
    resultat = lancer_collecte()
    assert resultat.code is None and resultat.lectures[0].temperature_celsius == 23
    assert resultat.lectures[0].code == "rapport_partiel"
    assert [arguments for _, arguments, _ in trace.appels] == [_VERSION, _ATA]
    assert all(executable == "/usr/sbin/smartctl" for executable, _, _ in trace.appels)
    assert all(options == {
        "stdin": superviseur.subprocess.DEVNULL, "stdout": superviseur.subprocess.PIPE,
        "stderr": superviseur.subprocess.PIPE, "shell": False,
        "env": {"LC_ALL": "C", "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}, "cwd": "/", "start_new_session": True,
    } for _, _, options in trace.appels)
    assert [chemin for op, chemin in ata.appels if op == "noeud"] == ["sda"] * 4
    assert all(p.stdout.ferme and p.stderr.ferme for p in trace.processus)


@pytest.mark.parametrize("changement", ["avant", "apres"])
def test_identite_modifiee_ecarte_la_lecture(simuler_commandes, lancer_collecte, ata, changement):
    def remplacer():
        ata.valeurs[_DISKSEQ] = b"44\n"

    version = {"document": enveloppe(_VERSION)}
    reponses = [version]
    if changement == "avant":
        version["avant_retour"] = remplacer
    else:
        reponses.append({"document": rapport(temperature={"current": 23}), "avant_retour": remplacer})
    trace = simuler_commandes(reponses)
    lecture, = lancer_collecte().lectures
    assert lecture.code == "identite_modifiee" and lecture.temperature_celsius is None
    assert len(trace.appels) == (1 if changement == "avant" else 2)


def test_identite_et_kname_externes_refuses(simuler_commandes, lancer_collecte, identite):
    trace = simuler_commandes([])
    for identites in (("/dev/sda",), (identite, identite),
                       (replace(identite, bloc=replace(identite.bloc, kname="../sda")),)):
        assert lancer_collecte(identites=identites).code == "identite_invalide"
    assert not trace.recherches


@pytest.mark.parametrize("retour,mode,messages,attendu", [
    (3, {"ata_value": 0, "name": "STANDBY"}, [], "veille"),
    (3, {"ata_value": 1, "name": "STANDBY_Y"}, [], "veille"),
    (3, {"ata_value": -1, "name": "SLEEP"}, [], "energie_non_verifiable"),
    (3, None, [], "energie_non_verifiable"),
    (3, {"ata_value": False, "name": "STANDBY"}, [], "energie_non_verifiable"),
    (5, None, ["CHECK POWER MODE not implemented, exit(5)"], "energie_non_verifiable"),
    (5, None, ["CHECK POWER MODE returned unknown value 0x72, exit(5)"], "energie_non_verifiable"),
    (5, None, [], "retour_incoherent"),
    (5, {"ata_value": 0, "name": "STANDBY"}, ["CHECK POWER MODE not implemented, exit(5)"], "retour_incoherent"),
])
def test_codes_anticipes_ne_sont_pas_des_masques(retour, mode, messages, attendu):
    document = rapport(retour)
    document.pop("power_mode")
    if mode is not None:
        document["power_mode"] = mode
    document["smartctl"]["messages"] = [{"string": message, "severity": "information"} for message in messages]
    lecture = interpreter_rapport(json_octets(document), retour, _ATA)
    assert lecture.code == attendu and lecture.bits is None


@pytest.mark.parametrize("retour,verdict,attendu", [
    (0, None, "rapport_partiel"),
    (1, True, "echec_commande"),
    (2, None, "smart_indisponible"),
    (4, True, "smart_indisponible"),
    (8, False, "rapport_partiel"),
    (8 | 16, False, "rapport_partiel"),
    (16, True, "retour_incoherent"),
    (32, True, "rapport_partiel"),
    (64, True, "rapport_partiel"),
    (128, True, "rapport_partiel"),
    (8 | 32, False, "retour_incoherent"),
    (8, True, "retour_incoherent"),
    (0, False, "retour_incoherent"),
    (8 | 64 | 128, False, "rapport_partiel"),
])
def test_masque_ata_et_verdict(retour, verdict, attendu):
    lecture = interpreter_rapport(json_octets(rapport(
        retour, smart_status={"passed": verdict}, temperature={"current": 23},
    )), retour, _ATA)
    assert lecture.code == attendu and lecture.bits == BitsSmart(retour)
    if attendu == "retour_incoherent":
        assert lecture.verdict_rapporte is None and lecture.temperature_celsius == 23


@pytest.mark.parametrize("brut", [b"\xff", b"[]", b"{bad", b'{"a":1,"a":2}', b'{"a":NaN}', b'{"a":1e9999}'])
def test_json_strict(brut):
    assert interpreter_rapport(brut, 0, _ATA).code == "structure_invalide"


def test_identite_type_et_statut_json_doivent_concorder():
    for changement in ("argv", "nom", "type", "code", "schema"):
        document = rapport(smart_status={"passed": True})
        if changement == "argv":
            document["smartctl"]["argv"][-1] = "/dev/inattendu"
        elif changement == "nom":
            document["device"]["name"] = "/dev/inattendu"
        elif changement == "type":
            document["device"]["type"] = "sat"
        elif changement == "code":
            document["smartctl"]["exit_status"] = 8
        else:
            document["json_format_version"] = [True, 0]
        lecture = interpreter_rapport(json_octets(document), 0, _ATA)
        assert lecture.code == ("version_incompatible" if changement == "schema" else "retour_incoherent")
        assert lecture.verdict_rapporte is None


def test_confidentialite_et_bornes(simuler_commandes, lancer_collecte):
    prive = "MARQUEUR_PRIVE"
    document = rapport(
        serial_number=prive, wwn={"id": prive}, diskseq=prive, ata_smart_attributes={"table": [{"raw": prive}]},
        smart_status={"passed": True}, temperature={"current": False}, power_on_time={"hours": 2**64 - 1},
        power_cycle_count=2**64,
    )
    document["smartctl"]["messages"] = [{"string": prive, "severity": "warning"}]
    simuler_commandes([{"document": enveloppe(_VERSION)}, {"document": document}])
    lecture, = lancer_collecte().lectures
    assert lecture.heures_fonctionnement == 2**64 - 1 and lecture.verdict_rapporte is True
    assert lecture.cycles_alimentation is None and lecture.temperature_celsius is None
    chaine = json.dumps(asdict(lecture))
    assert prive not in chaine and "/dev/" not in chaine and "diskseq" not in chaine


@pytest.mark.parametrize("reponse,code", [
    ({"stdout": b"x" * (1024 * 1024), "stderr": b"x"}, "sortie_trop_grande"),
    ({"delai_flux": True}, "delai_depasse"),
    ({"stdout": b"", "retour": -9}, "echec_commande"),
    ({"document": rapport(), "stderr": b"message prive"}, "echec_commande"),
])
def test_supervision_des_erreurs_sur_disque(simuler_commandes, lancer_collecte, reponse, code, ata):
    trace = simuler_commandes([{"document": enveloppe(_VERSION)}, reponse])
    ata.appels.clear()
    lecture, = lancer_collecte().lectures
    assert lecture.code == code and len(trace.appels) == 2
    assert [chemin for op, chemin in ata.appels if op == "noeud"] == ["sda"] * 4
    assert trace.processus[-1].stdout.ferme and trace.processus[-1].stderr.ferme


@pytest.mark.parametrize("position", ["version", "disque"])
def test_residuel_bloque_les_reprises(simuler_commandes, lancer_collecte, position):
    blocage = {"delai_flux": True, "bloque": True}
    reponses = [blocage] if position == "version" else [{"document": enveloppe(_VERSION)}, blocage]
    trace = simuler_commandes(reponses)
    resultat = lancer_collecte()
    assert (resultat.code if position == "version" else resultat.lectures[0].code) == "delai_depasse"
    assert lancer_collecte().code == "processus_smart_residuel"
    assert len(trace.appels) == len(reponses)
    assert superviseur._PROCESSUS_RESIDUELS["smart"] is trace.processus[-1]
    assert trace.processus[-1].attentes == [0.2]
    trace.processus[-1].termine = True
    reprise = simuler_commandes([{"document": enveloppe(_VERSION)}, {"document": rapport()}])
    assert lancer_collecte().lectures[0].code == "smart_indisponible"
    assert len(reprise.appels) == 2 and "smart" not in superviseur._PROCESSUS_RESIDUELS


def test_collecte_concurrente_refusee_pendant_le_lot(simuler_commandes, lancer_collecte):
    def verifier_verrou():
        assert lancer_collecte().code == "collecte_smart_en_cours"

    trace = simuler_commandes([
        {"document": enveloppe(_VERSION), "avant_retour": verifier_verrou},
        {"document": rapport(), "avant_retour": verifier_verrou},
    ])
    assert lancer_collecte().lectures[0].code == "smart_indisponible"
    assert len(trace.appels) == 2


def test_budget_global_deja_epuise(simuler_commandes, lancer_collecte):
    trace = simuler_commandes([])
    assert lancer_collecte(echeance=100.1).code == "budget_epuise"
    assert trace.recherches == []


def test_echeances_reservent_le_nettoyage_et_les_deux_secondes(simuler_commandes, lancer_collecte):
    trace = simuler_commandes([
        {"document": enveloppe(_VERSION), "duree": 1.5},
        {"document": rapport()},
    ])
    lancer_collecte(echeance=102.5)
    assert trace.echeances == [(100, 102), (101.5, 102.1)]


def test_version_peut_epuiser_la_fenetre_disponible(simuler_commandes, lancer_collecte):
    trace = simuler_commandes([{"document": enveloppe(_VERSION), "duree": 1.4}])
    resultat = lancer_collecte(echeance=101.5)
    assert resultat.lectures[0].code == "budget_epuise"
    assert [arguments for _, arguments, _ in trace.appels] == [_VERSION]


def _ajouter_disque_synthetique(ata, numero, kname):
    """Réplique la forme de la fixture ATA avec un autre port et une autre identité."""
    remplacement = {
        "8:0": f"8:{numero * 16}", "sda": kname, "ata1": f"ata{numero + 1}", "host0": f"host{numero}",
        "target0:0:0": f"target{numero}:0:0", "0:0:0:0": f"{numero}:0:0:0",
        "link1": f"link{numero + 1}", "dev1.0": f"dev{numero + 1}.0",
    }

    def transposer(chemin):
        return tuple(remplacement.get(composant, composant) for composant in chemin)

    liens = {transposer(cle): "/".join(transposer(valeur.split("/"))) for cle, valeur in ata.liens.items()}
    valeurs = {transposer(cle): f"8:{numero * 16}\n".encode() if cle[-1] == "dev" else valeur
               for cle, valeur in ata.valeurs.items() if transposer(cle) != cle}
    ata.dossiers.update({transposer(chemin) for chemin in ata.dossiers})
    ata.liens.update(liens)
    ata.valeurs.update(valeurs)


@pytest.fixture
def trois_identites(ata, identite, monkeypatch):
    from os import makedev

    _ajouter_disque_synthetique(ata, 1, "sdb")
    _ajouter_disque_synthetique(ata, 2, "sdc")

    def noeud(kname):
        numero = {"sda": 0, "sdb": 1, "sdc": 2}[kname]
        return SimpleNamespace(**{**vars(ata.noeud), "st_rdev": makedev(8, numero * 16), "st_ino": 5 + numero})

    monkeypatch.setattr(ata, "noeud_bloc", noeud)
    suivants = tuple(identifier_smart(
        replace(_BLOC, maj_min=f"8:{numero * 16}", kname=kname), acces=ata,
    ).identite for numero, kname in ((1, "sdb"), (2, "sdc")))
    assert all(identites is not None for identites in suivants)
    return (identite, *suivants)


@pytest.mark.parametrize("duree_disque,second_lance", [(1.0, True), (2.0, False)])
def test_budget_famille_et_quota(simuler_commandes, lancer_collecte, trois_identites, duree_disque, second_lance):
    commande_secondaire = (*_ATA[:-1], "/dev/sdb")
    reponses = [{"document": enveloppe(_VERSION), "duree": 1.8},
                {"document": rapport(), "duree": duree_disque}]
    if second_lance:
        reponses.append({"document": rapport(arguments=commande_secondaire)})
    trace = simuler_commandes(reponses)
    resultat = lancer_collecte(identites=trois_identites)
    assert resultat.ignores_quota == 1 and len(resultat.lectures) == 2
    attendues = [_VERSION, _ATA]
    if second_lance:
        attendues.append(commande_secondaire)
        assert trace.echeances[-1] == pytest.approx((102.8, 103.6))
    else:
        assert resultat.lectures[-1].code == "budget_epuise"
    assert [arguments for _, arguments, _ in trace.appels] == attendues
    assert all(fin <= 103.6 and fin - debut <= 2 for debut, fin in trace.echeances)


def test_residuel_empeche_le_deuxieme_disque_du_lot(simuler_commandes, lancer_collecte, trois_identites):
    trace = simuler_commandes([
        {"document": enveloppe(_VERSION)}, {"delai_flux": True, "bloque": True},
    ])
    resultat = lancer_collecte(identites=trois_identites)
    assert [lecture.code for lecture in resultat.lectures] == ["delai_depasse", "processus_smart_residuel"]
    assert [arguments for _, arguments, _ in trace.appels] == [_VERSION, _ATA]


@pytest.mark.parametrize("support,code", [
    ({"enabled": "false"}, "structure_invalide"),
    ({"available": False, "enabled": True}, "retour_incoherent"),
    ({"enabled": False}, "retour_incoherent"),
])
def test_support_smart_malforme_ou_contradictoire(support, code):
    lecture = interpreter_rapport(json_octets(rapport(smart_support=support, power_cycle_count=1)), 0, _ATA)
    assert lecture.code == code and lecture.cycles_alimentation is None


@pytest.mark.parametrize("version,stderr", [([7, 5], b"MARQUEUR_PRIVE"), ([7, 5], b"  "), ([7, 4], b"MARQUEUR_PRIVE")])
def test_version_rejetee_si_stderr_non_vide(simuler_commandes, lancer_collecte, version, stderr):
    document = enveloppe(_VERSION)
    document["smartctl"]["version"] = version
    trace = simuler_commandes([{"document": document, "stderr": stderr}, {"document": rapport()}])
    resultat = lancer_collecte()
    assert resultat.code == "echec_commande"
    assert resultat.tentatives == 0 and not resultat.lectures
    assert [arguments for _, arguments, _ in trace.appels] == [_VERSION]
    assert trace.recherches == ["/usr/bin/smartctl"]
    assert "MARQUEUR_PRIVE" not in repr(resultat)
    assert not superviseur._VERROU_SMART.locked()


def test_version_refusee_par_les_permissions_sans_repli(simuler_commandes, lancer_collecte, monkeypatch):
    simuler_commandes([])
    appels = []

    def refuser(arguments, **options):
        appels.append(tuple(arguments))
        raise PermissionError("MARQUEUR_PRIVE")

    monkeypatch.setattr(superviseur.subprocess, "Popen", refuser)
    resultat = lancer_collecte()
    assert resultat.code == "permissions_insuffisantes"
    assert resultat.tentatives == 0 and not resultat.lectures
    assert appels == [("/usr/bin/smartctl", *_VERSION)]
    assert "MARQUEUR_PRIVE" not in repr(resultat)
    assert not superviseur._VERROU_SMART.locked()


def test_version_hors_budget_prioritaire_sur_stderr(simuler_commandes, lancer_collecte):
    trace = simuler_commandes([{"document": enveloppe(_VERSION), "stderr": b" ", "duree": 1.6}])
    resultat = lancer_collecte(echeance=101.5)
    assert resultat.code == "budget_epuise"
    assert resultat.tentatives == 0 and not resultat.lectures
    assert [arguments for _, arguments, _ in trace.appels] == [_VERSION]
    assert trace.recherches == ["/usr/bin/smartctl"]
    assert not superviseur._VERROU_SMART.locked()
