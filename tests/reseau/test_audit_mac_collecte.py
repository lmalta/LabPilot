import os
import sys
import textwrap
import time
from threading import Barrier, Lock

import pytest

from labpilot.reseau import audit_mac_collecte as collecte
from labpilot.reseau.audit_mac_contrats import construire_audit_mac
from labpilot.bridge.bridge import traiter_requete
from labpilot.proxmox.proxmox_http import ErreurProxmox


def invite(vmid, **champs):
    return {"vmid": vmid, "type": "qemu", "node": "pve-exemple", "status": "stopped", **champs}


class TransportSimule:
    def __init__(self, ressources, synchronisation=None):
        self.ressources = ressources
        self.synchronisation = synchronisation
        self.appels = []
        self.simultanees = 0
        self.maximum = 0
        self.verrou = Lock()

    def lire_donnees(self, chemin, *, methode):
        with self.verrou:
            self.appels.append((chemin, methode))
        if chemin.endswith("?type=vm"):
            if isinstance(self.ressources, Exception):
                raise self.ressources
            return self.ressources
        with self.verrou:
            self.simultanees += 1
            self.maximum = max(self.maximum, self.simultanees)
        try:
            if self.synchronisation is not None:
                self.synchronisation.wait(timeout=4)
            return {"net0": "virtio=02:00:5e:00:53:01", "description": "marqueur-brut-fictif"}
        finally:
            with self.verrou:
                self.simultanees -= 1


def collecte_simulee(transport):
    protocole = collecte._Protocole()

    def envoyer(message, **_):
        with transport.verrou:
            protocole.recevoir(message)
        return True

    collecte._collecter_enfant(envoyer, time.monotonic() + 10, lambda: transport)
    assert protocole.etat_execution is not None
    return protocole.restitution()


@pytest.mark.parametrize(("ressources", "recenses", "diagnostic"), [
    ([], 0, None),
    (ErreurProxmox("tls"), None, "tls"),
    ({}, None, "structure_invalide"),
])
def test_inventaire_vide_ou_indisponible(ressources, recenses, diagnostic):
    transport = TransportSimule(ressources)
    couverture, occurrences, diagnostics, _ = collecte_simulee(transport)
    assert transport.appels == [("/api2/json/cluster/resources?type=vm", "GET")]
    assert couverture["recenses"] == recenses
    assert occurrences == []
    assert [d["code"] for d in diagnostics] == ([diagnostic] if diagnostic else [])


def test_cibles_ambigues_invalides_et_arretees_determinisme():
    ressources = [
        invite(104, type="lxc"), invite(103, node="pve/invalide"), invite(102), invite("102"),
        None, invite(101), invite(105, status={"brut": "marqueur-brut-fictif"}),
    ]
    transport = TransportSimule(ressources)
    couverture, occurrences, diagnostics, _ = collecte_simulee(transport)
    assert (couverture, occurrences, diagnostics, "fin_normale") == collecte_simulee(
        TransportSimule(ressources[::-1]),
    )
    assert couverture["recenses"] == 6 and couverture["cibles_non_resolues"] == 3
    assert couverture["completes"] == 3
    assert transport.appels[0] == ("/api2/json/cluster/resources?type=vm", "GET")
    assert set(transport.appels[1:]) == {
        (f"/api2/json/nodes/pve-exemple/{type_invite}/{vmid}/config?current=1", "GET")
        for type_invite, vmid in (("qemu", 101), ("lxc", 104), ("qemu", 105))
    }
    assert len(transport.appels) == 4
    assert occurrences[0]["etat"]["valeur"] == "arrete"
    assert occurrences[-1]["etat"]["etat"] == "inconnu"
    assert "marqueur-brut-fictif" not in repr((occurrences, diagnostics))


def test_limites_concurrence_et_nombre_de_tentatives():
    transport = TransportSimule([invite(vmid) for vmid in range(101, 606)], Barrier(4))
    couverture, occurrences, diagnostics, _ = collecte_simulee(transport)
    assert transport.maximum == 4
    assert couverture["completes"] == 500 and couverture["non_tentees"] == 5
    assert len(transport.appels) == 501
    assert len(set(transport.appels)) == 501
    assert len(occurrences) == 500
    assert diagnostics == [{"source": "audit", "code": "plafond_configurations", "nombre": 5}]


def test_projection_partielle_et_erreur_individuelle():
    class Transport(TransportSimule):
        def lire_donnees(self, chemin, *, methode):
            if "/101/config" in chemin:
                return {
                    "net0": "name=eth0,hwaddr=02:00:5e:00:53:01,link_down=brut-fictif",
                    "net01": "name=eth1,hwaddr=02:00:5e:00:53:02",
                    "net2": "name=eth2,hwaddr=02:00:5e:00:53:03,tag=invalide",
                }
            if "/102/config" in chemin:
                raise ErreurProxmox("permissions")
            return super().lire_donnees(chemin, methode=methode)

    couverture, occurrences, diagnostics, _ = collecte_simulee(Transport([invite(101, type="lxc"), invite(102)]))
    assert couverture["partielles"] == couverture["indisponibles"] == 1
    assert [o["qualite"] for o in occurrences] == ["validee", "indice_ligne_rejetee"]
    assert occurrences[0]["link_down"]["etat"] == "indisponible"
    assert {d["code"]: d.get("nombre") for d in diagnostics} == {
        "lignes_rejetees": 1, "structure_invalide": 2, "permissions": None,
    }
    assert "brut-fictif" not in repr((occurrences, diagnostics))
    assert construire_audit_mac(couverture, occurrences, diagnostics=diagnostics)["statut"] == "partielle"


_ENTETE = """
import json, os, signal, sys, time
fd = int(sys.argv[1])
def envoyer(message):
    os.write(fd, (json.dumps(message) + "\\n").encode())
"""


def commande(script):
    return sys.executable, "-c", textwrap.dedent(_ENTETE) + textwrap.dedent(script)


_INVENTAIRE_SYNT = """
envoyer({"type": "inventaire", "cibles_non_resolues": 0, "cibles": [
    {"vmid": vmid, "type_invite": "qemu", "noeud": "pve-exemple", "etat": "stopped"}
    for vmid in (101, 102, 103)
]})
envoyer({"type": "debut", "vmid": 101})
envoyer({"type": "resultat", "vmid": 101, "etat": "completes", "occurrences": [{
    "vmid": 101, "type": "qemu", "noeud": "pve-exemple", "interface": "net0",
    "etat": "arrete", "qualite": "validee", "mac": "02:00:5e:00:53:01"
}], "diagnostics": []})
envoyer({"type": "debut", "vmid": 102})
"""


def test_enfant_bloque_arret_force_reutilisation_et_stdout_isole(tmp_path):
    pid = tmp_path / "pid"
    script = f"""
signal.signal(signal.SIGTERM, signal.SIG_IGN)
with open({str(pid)!r}, "w") as sortie:
    sortie.write(str(os.getpid()))
print("sortie parasite", flush=True)
""" + _INVENTAIRE_SYNT + "while True: signal.pause()\n"
    debut = time.monotonic()
    couverture, occurrences, diagnostics, _ = collecte._superviser(commande(script), 1.5, 2.5)
    assert time.monotonic() - debut < 4
    assert couverture["completes"] == couverture["non_tentees"] == couverture["interrompues"] == 1
    assert [o["vmid"] for o in occurrences] == [101]
    assert diagnostics == [{"source": "audit", "code": "budget_temps_atteint"}]
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid.read_text()), 0)
    assert traiter_requete({"name": "heure_actuelle"})["success"] is True
    suivant, _, diagnostics, _ = collecte._superviser(commande("""
envoyer({"type": "inventaire", "cibles_non_resolues": 0, "cibles": []})
envoyer({"type": "fin"})
"""), 2, 2)
    assert suivant["recenses"] == 0
    assert diagnostics == []


@pytest.mark.parametrize(("suite", "code"), [
    ("os._exit(3)", "collecte_interrompue"),
    ('envoyer({"type": "debut", "vmid": 102})', "structure_invalide"),
    ('envoyer({"type": "debut", "vmid": 999})', "structure_invalide"),
    ('envoyer({"type": "fin"})', "structure_invalide"),
    ('os.write(fd, b"marqueur-brut-fictif\\n")', "structure_invalide"),
])
def test_evenement_invalide_ou_arret_imprevu_preserve_resultats(suite, code):
    couverture, _, diagnostics, _ = collecte._superviser(commande(_INVENTAIRE_SYNT + suite), 2, 2)
    assert couverture["completes"] == couverture["non_tentees"] == couverture["interrompues"] == 1
    assert diagnostics == [{"source": "audit", "code": code}]


def test_echec_demarrage():
    couverture, occurrences, diagnostics, _ = collecte._superviser(("/chemin-fictif-inexistant/labpilot",), 1, 1)
    assert couverture["recenses"] is None
    assert occurrences == []
    assert diagnostics == [{"source": "inventaire", "code": "collecte_interrompue"}]


def test_message_hors_limites(monkeypatch):
    monkeypatch.setattr(collecte, "_MAX_MESSAGE", 128)
    couverture, occurrences, diagnostics, _ = collecte._superviser(
        commande('os.write(fd, b"x" * 129)'), 2, 2,
    )
    assert couverture["recenses"] is None
    assert occurrences == []
    assert diagnostics == [{"source": "inventaire", "code": "limite_depassee"}]


def test_protocole_refuse_resultat_duplique_et_occurrence_hors_cible():
    protocole = collecte._Protocole()
    protocole.recevoir({
        "type": "inventaire", "cibles_non_resolues": 0, "cibles": [
            {"vmid": 101, "type_invite": "qemu", "noeud": "pve-exemple", "etat": "stopped"},
        ],
    })
    protocole.recevoir({"type": "debut", "vmid": 101})
    resultat = {"type": "resultat", "vmid": 101, "etat": "completes", "diagnostics": []}
    with pytest.raises(ValueError):
        protocole.recevoir({**resultat, "occurrences": [{
            "vmid": 102, "type": "qemu", "noeud": "pve-exemple", "interface": "net0",
            "etat": "arrete", "qualite": "validee", "mac": "02:00:5e:00:53:01",
        }]})
    protocole.recevoir({**resultat, "occurrences": []})
    with pytest.raises(ValueError):
        protocole.recevoir({**resultat, "occurrences": []})


def test_enfant_reel_avec_transport_simule_et_donnees_assainies(capfd):
    script = """
import sys
from labpilot.reseau.audit_mac_collecte import _executer_enfant

class Transport:
    def lire_donnees(self, route, *, methode):
        if route == "/api2/json/cluster/resources?type=vm":
            return [{"vmid": 101, "node": "pve-exemple", "type": "qemu", "status": "stopped"}]
        assert route == "/api2/json/nodes/pve-exemple/qemu/101/config?current=1"
        assert methode == "GET"
        return {"net0": "virtio=02:00:5e:00:53:01", "description": "marqueur-brut-fictif"}

_executer_enfant(int(sys.argv[1]), float(sys.argv[2]), Transport)
"""
    couverture, occurrences, diagnostics, _ = collecte._superviser((sys.executable, "-c", script), 3, 2)
    assert couverture["completes"] == 1
    assert occurrences[0]["mac"] == "02:00:5e:00:53:01"
    assert "marqueur-brut-fictif" not in repr(occurrences)
    assert diagnostics == []
    assert capfd.readouterr() == ("", "")


def test_budget_expire_ne_declenche_aucune_tentative():
    transport = TransportSimule([invite(101)])
    messages = []
    collecte._collecter_enfant(lambda message: messages.append(message), 0, lambda: transport)
    assert transport.appels == []
    assert messages == [{"type": "erreur", "code": "budget_temps_atteint"}]


def test_aucun_nouvel_enfant_tant_que_le_residuel_n_est_pas_recupere(monkeypatch):
    class Residuel:
        def poll(self):
            return None

    monkeypatch.setattr(collecte, "_RESIDUEL", Residuel())

    def lancer(*args, **kwargs):
        pytest.fail("Un deuxième processus enfant a été lancé.")

    monkeypatch.setattr(collecte.subprocess, "Popen", lancer)
    couverture, occurrences, diagnostics, _ = collecte._superviser(("fictif",), 1, 1)
    assert couverture["recenses"] is None
    assert occurrences == []
    assert diagnostics == [{"source": "inventaire", "code": "collecte_interrompue"}]


def test_inventaire_hors_limites(monkeypatch):
    monkeypatch.setattr(collecte, "_MAX_INVENTAIRE", 1)
    script = """
import sys
from labpilot.reseau import audit_mac_collecte as collecte

class Transport:
    def lire_donnees(self, route, *, methode):
        return [None, None]

collecte._MAX_INVENTAIRE = 1
collecte._executer_enfant(int(sys.argv[1]), float(sys.argv[2]), Transport)
"""
    couverture, occurrences, diagnostics, _ = collecte._superviser((sys.executable, "-c", script), 3, 2)
    assert couverture["recenses"] is None
    assert occurrences == []
    assert diagnostics == [{"source": "inventaire", "code": "limite_depassee"}]


def _lire_canaux(monkeypatch, evenements, limite, surplus=b""):
    import json

    contenu = b"".join(json.dumps(message).encode() + b"\n" for message in evenements)
    monkeypatch.setattr(collecte, "_MAX_CANAL", len(contenu) + limite)
    lecture, ecriture = os.pipe()
    try:
        # Un seul bloc de lecture contient le résultat complet et l’éventuel surplus.
        with os.fdopen(ecriture, "wb") as sortie:
            sortie.write(contenu + surplus)
        protocole = collecte._Protocole()
        collecte._recevoir_evenements(lecture, protocole, time.monotonic() + 2)
        return protocole.restitution()
    finally:
        os.close(lecture)


@pytest.mark.parametrize("surplus", [b"", b"x"])
def test_canal_accepte_message_complet_exactement_a_la_limite(monkeypatch, surplus):
    resultat = _lire_canaux(monkeypatch, [
        {"type": "inventaire", "cibles_non_resolues": 0, "cibles": []}, {"type": "fin"},
    ], 0, surplus)
    assert resultat.couverture["recenses"] == 0
    assert resultat.etat_execution == ("interruption_superviseur" if surplus else "fin_normale")
    assert resultat.diagnostics == ([{"source": "audit", "code": "limite_depassee"}] if surplus else [])


def test_depassement_du_canal_conserve_resultat_complet_du_bloc(monkeypatch):
    resultat = _lire_canaux(monkeypatch, [
        {"type": "inventaire", "cibles_non_resolues": 0, "cibles": [
            {"vmid": 101, "type_invite": "qemu", "noeud": "pve-exemple", "etat": "stopped"},
        ]},
        {"type": "debut", "vmid": 101},
        {"type": "resultat", "vmid": 101, "etat": "completes", "occurrences": [], "diagnostics": []},
    ], 3, b'{"type":"fin"}\n')
    assert resultat.couverture["completes"] == 1
    assert resultat.couverture["interrompues"] == 0
    assert resultat.etat_execution == "interruption_superviseur"
    assert resultat.diagnostics == [{"source": "audit", "code": "limite_depassee"}]


def test_erreur_enfant_apres_toutes_les_configurations_classe_separement():
    resultat = collecte._superviser(commande("""
envoyer({"type": "inventaire", "cibles_non_resolues": 0, "cibles": [
    {"vmid": 101, "type_invite": "qemu", "noeud": "pve-exemple", "etat": "stopped"},
]})
envoyer({"type": "debut", "vmid": 101})
envoyer({"type": "resultat", "vmid": 101, "etat": "completes", "occurrences": [], "diagnostics": []})
envoyer({"type": "erreur", "code": "collecte_interrompue"})
while True: signal.pause()
"""), 3, 2)
    assert resultat.couverture["completes"] == resultat.couverture["recenses"] == 1
    assert resultat.couverture["interrompues"] == 0
    assert resultat.etat_execution == "erreur_enfant"
    assert resultat.diagnostics == [{"source": "audit", "code": "collecte_interrompue"}]


@pytest.mark.parametrize("alias", [True, 1.0, "1", "0" * 25 + "1", " +001 "])
def test_identifiant_mal_type_ne_masque_pas_ambiguite(alias):
    resultat = collecte_simulee(TransportSimule([invite(1), invite(alias), invite(2)]))
    assert resultat.couverture["recenses"] == 2
    assert resultat.couverture["cibles_non_resolues"] == 1
    assert [o["vmid"] for o in resultat.occurrences] == [2]


@pytest.mark.parametrize("vmid", [True, False, 101.0, 101.5, "101", "abc", None])
def test_entree_invalide_isolee_comptee_et_jamais_tentee(vmid):
    resultat = collecte_simulee(TransportSimule([invite(vmid)]))
    assert resultat.couverture["recenses"] == resultat.couverture["cibles_non_resolues"] == 1
    assert resultat.couverture["completes"] == resultat.couverture["non_tentees"] == 0


def test_recuperation_differee_attend_la_terminaison_sans_echeance():
    import subprocess
    from threading import Event, Thread

    enfant = subprocess.Popen(
        (sys.executable, "-c", "import sys; sys.stdin.buffer.read()"),
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    entree_attente = Event()
    vrai_wait = enfant.wait

    def attendre(*, timeout=None):
        assert timeout is None
        entree_attente.set()
        return vrai_wait()

    enfant.wait = attendre
    thread = Thread(target=collecte._recuperer_differe, args=(enfant,), daemon=True)
    thread.start()
    try:
        assert entree_attente.wait(timeout=2)
        assert thread.is_alive()
    finally:
        enfant.stdin.close()
        thread.join(timeout=3)
        if thread.is_alive():
            enfant.kill()
            thread.join(timeout=3)
    assert not thread.is_alive()
    assert enfant.returncode == 0
    with pytest.raises(ProcessLookupError):
        os.kill(enfant.pid, 0)


@pytest.mark.parametrize("etape", [
    "poll", "terminate", "kill", "attente", "attente_apres_kill",
    "creation_fil", "demarrage_fil", "poll_et_demarrage_fil",
])
def test_interruption_nettoyage_conserve_enfant_suivi(monkeypatch, etape):
    interruption = KeyboardInterrupt("interruption fictive")
    interruptions = []
    enfants = []
    communications = []
    fils = []
    vrai_pipe = os.pipe

    def interrompre(point):
        points = ("poll", "demarrage_fil") if etape == "poll_et_demarrage_fil" else (etape,)
        if point in points and point not in interruptions:
            interruptions.append(point)
            if point == "demarrage_fil" and etape == "poll_et_demarrage_fil":
                raise KeyboardInterrupt("seconde interruption fictive")
            raise interruption

    class Enfant:
        returncode = None
        signale = False

        def poll(self):
            assert collecte._RESIDUEL is self
            interrompre("poll")
            return self.returncode

        def terminate(self):
            interrompre("terminate")

        def kill(self):
            interrompre("kill")
            self.signale = True

        def wait(self, *, timeout=None):
            if timeout is None:
                self.returncode = 0
                return 0
            interrompre("attente_apres_kill" if self.signale else "attente")
            raise collecte.subprocess.TimeoutExpired("enfant fictif", timeout)

    class Fil:
        def __init__(self, *, target, args, daemon):
            assert daemon
            assert args == (enfants[0],)
            assert collecte._RESIDUEL is enfants[0]
            interrompre("creation_fil")
            self.target = target
            self.args = args

        def start(self):
            fils.append(self)
            interrompre("demarrage_fil")

    def lancer(*args, **kwargs):
        enfant = Enfant()
        if enfants:
            enfant.returncode = 0
        enfants.append(enfant)
        return enfant

    def ouvrir_canal():
        canal = vrai_pipe()
        communications.append(canal)
        return canal

    def recevoir(fd, protocole, echeance):
        assert collecte._RESIDUEL is enfants[-1]

    monkeypatch.setattr(collecte, "_RESIDUEL", None)
    monkeypatch.setattr(collecte.os, "pipe", ouvrir_canal)
    monkeypatch.setattr(collecte.subprocess, "Popen", lancer)
    monkeypatch.setattr(collecte, "_recevoir_evenements", recevoir)
    monkeypatch.setattr(collecte, "Thread", Fil)

    with pytest.raises(KeyboardInterrupt) as capture:
        collecte._superviser(("fictif",), 1, 1)
    assert capture.value is interruption
    assert collecte._RESIDUEL is enfants[0]
    assert not collecte._VERROU.locked()
    for fd in communications[0]:
        with pytest.raises(OSError):
            os.fstat(fd)

    for _ in range(2):
        refuse = collecte._superviser(("fictif",), 1, 1)
        assert refuse.couverture["recenses"] is None
        assert refuse.occurrences == []
        assert refuse.diagnostics == [{"source": "inventaire", "code": "collecte_interrompue"}]
    assert len(communications) == len(enfants) == 1
    assert len(fils) == (0 if etape == "creation_fil" else 1)

    enfant = enfants[0]
    if fils:
        fils[0].target(*fils[0].args)
    else:
        enfant.returncode = 0
    collecte._superviser(("fictif",), 1, 1)
    assert collecte._RESIDUEL is None
    assert len(enfants) == len(communications) == 2
    assert not collecte._VERROU.locked()


@pytest.mark.parametrize("etape", ["fermeture_ecriture", "reception"])
def test_enfant_suivi_des_son_lancement(monkeypatch, etape):
    vrai_close = os.close
    lecture, ecriture = os.pipe()
    interruption = KeyboardInterrupt("collecte interrompue fictive")

    class Enfant:
        returncode = 0

        def poll(self):
            assert collecte._RESIDUEL is self
            return self.returncode

    enfant = Enfant()

    def fermer(fd):
        assert collecte._RESIDUEL is enfant
        vrai_close(fd)
        if fd == ecriture and etape == "fermeture_ecriture":
            raise interruption

    def recevoir(fd, protocole, echeance):
        assert collecte._RESIDUEL is enfant
        assert etape == "reception"
        raise interruption

    try:
        # Limiter le remplacement de os.close au seul appel supervisé.
        with monkeypatch.context() as patch:
            patch.setattr(collecte, "_RESIDUEL", None)
            patch.setattr(collecte.os, "pipe", lambda: (lecture, ecriture))
            patch.setattr(collecte.os, "close", fermer)
            patch.setattr(collecte.subprocess, "Popen", lambda *args, **kwargs: enfant)
            patch.setattr(collecte, "_recevoir_evenements", recevoir)
            with pytest.raises(KeyboardInterrupt) as capture:
                collecte._superviser(("fictif",), 1, 1)
            assert capture.value is interruption
            assert collecte._RESIDUEL is None
            assert not collecte._VERROU.locked()
        for fd in (lecture, ecriture):
            with pytest.raises(OSError):
                os.fstat(fd)
    finally:
        for fd in (lecture, ecriture):
            try:
                vrai_close(fd)
            except OSError:
                pass
