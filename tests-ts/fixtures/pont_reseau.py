"""Sources et incidents fictifs pour les tests du pont réseau."""

import re
import signal
import sys
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

# Le script est exécuté par chemin depuis la racine du dépôt de test.
sys.path.insert(0, str(Path.cwd()))

from labpilot.reseau import audit_mac_collecte, reseau_local, reseau_proxmox
from labpilot.bridge.bridge import main
from labpilot.proxmox.proxmox_http import ErreurProxmox


MARQUEUR = "configuration-privee-fictive-exclue"
MAC = "02:00:5e:00:53:01"
INVENTAIRE = "/api2/json/cluster/resources"


def erreur_proxmox(code):
    erreur = ErreurProxmox(code)
    erreur.args = (MARQUEUR,)
    return erreur


def invite(vmid):
    return {"type": "qemu", "node": "pve-exemple", "vmid": vmid, "status": "running"}


class SourceAudit:
    def __init__(self, scenario):
        self.scenario = scenario

    def lire_donnees(self, chemin, *, methode):
        assert methode == "GET"
        if chemin == INVENTAIRE + "?type=vm":
            if self.scenario == "erreur":
                raise erreur_proxmox("tls")
            fin = 123 if self.scenario == "complet" else (107 if self.scenario == "interrompu" else 103)
            return [invite(vmid) for vmid in range(101, fin)]
        correspondance = re.fullmatch(r"/api2/json/nodes/pve-exemple/qemu/([0-9]+)/config\?current=1", chemin)
        assert correspondance
        vmid = int(correspondance[1])
        if self.scenario == "interrompu" and vmid >= 103:
            signal.pause()
            raise AssertionError("Une source simulée bloquée a repris.")
        return {"net0": f"virtio={MAC},bridge=vmbr-exemple", "description": MARQUEUR}


class SourceProxmox:
    def __init__(self):
        noeud = {"type": "node", "node": "pve-exemple", "status": "online"}
        reseau = [{"iface": "eno1", "type": "eth", "active": True, "comments": MARQUEUR}]
        self.attendus = iter([
            (INVENTAIRE, [noeud]),
            ("/api2/json/nodes/pve-exemple/network", reseau),
            (INVENTAIRE, [noeud]),
            ("/api2/json/nodes/pve-exemple/network", reseau + [{"iface": "nom/invalide"}]),
            (INVENTAIRE, erreur_proxmox("permissions")),
            (INVENTAIRE, [invite(101)]),
            ("/api2/json/nodes/pve-exemple/qemu/101/config?current=1", {"net0": f"virtio={MAC}"}),
            (INVENTAIRE, [invite(101)]),
            ("/api2/json/nodes/pve-exemple/qemu/101/config?current=1", {"net0": f"virtio={MAC}"}),
            ("/api2/json/nodes/pve-exemple/qemu/101/agent/network-get-interfaces", {
                "result": [{"name": "ens3", "hardware-address": MAC}],
            }),
            (INVENTAIRE, [invite(101)]),
            ("/api2/json/nodes/pve-exemple/qemu/101/config?current=1", {"net0": f"virtio={MAC}"}),
            ("/api2/json/nodes/pve-exemple/qemu/101/agent/network-get-interfaces", erreur_proxmox("http")),
            (INVENTAIRE, [invite(101)]),
            ("/api2/json/nodes/pve-exemple/qemu/101/config?current=1", erreur_proxmox("permissions")),
            (INVENTAIRE, erreur_proxmox("connexion")),
        ])

    def lire_donnees(self, chemin, *, methode):
        attendu, valeur = next(self.attendus)
        assert (chemin, methode) == (attendu, "GET")
        if isinstance(valeur, Exception):
            raise valeur
        return valeur


def executer_pont():
    commandes = iter(
        (scenario, nom, commande)
        for scenario in ("complet", "partiel", "indisponible")
        for nom, commande in reseau_local._COMMANDES.items()
    )
    source_proxmox = SourceProxmox()
    scenarios = iter(("complet", "interrompu", "erreur_finale", "erreur"))
    superviser = audit_mac_collecte._superviser

    def commande_locale(commande):
        scenario, nom, attendue = next(commandes)
        assert commande == attendue
        if scenario == "indisponible":
            return None, "commande_indisponible"
        if scenario == "partiel" and nom == "routes_ipv6":
            return None, "delai_depasse"
        if nom == "interfaces":
            return [{"ifindex": 2, "ifname": "eth0", "flags": ["UP"], "operstate": "UP"}], None
        return [], None


    def lancer_audit(_commande, _budget, _reserve):
        scenario = next(scenarios)
        return superviser((sys.executable, __file__, scenario), 3, 2)

    with (
        patch.object(reseau_local, "_lire_commande", side_effect=commande_locale),
        patch.object(reseau_proxmox, "_transport_proxmox", return_value=source_proxmox),
        patch.object(audit_mac_collecte, "_superviser", side_effect=lancer_audit),
    ):
        main()
    assert next(commandes, None) is None
    assert next(source_proxmox.attendus, None) is None
    assert next(scenarios, None) is None


def executer_enfant(scenario, fd, echeance):
    # Garde-fou du harnais si le test est lui-même interrompu.
    signal.alarm(8)
    pool = audit_mac_collecte.ThreadPoolExecutor

    class PoolAvecErreurFinale(pool):
        def __exit__(self, *exc):
            super().__exit__(*exc)
            raise RuntimeError(MARQUEUR)

    with ExitStack() as ressources:
        if scenario == "erreur_finale":
            ressources.enter_context(patch.object(audit_mac_collecte, "ThreadPoolExecutor", PoolAvecErreurFinale))
        # Cette ligne doit rester invisible pour TypeScript, même en cas d’interruption.
        print("sortie-intermediaire-fictive", flush=True)
        audit_mac_collecte._executer_enfant(fd, echeance, lambda: SourceAudit(scenario))


with ExitStack() as protections:
    for nom in ("socket.socket.connect", "socket.socket.connect_ex", "socket.getaddrinfo"):
        protections.enter_context(patch(nom, side_effect=AssertionError("Accès réseau réel interdit.")))
    if len(sys.argv) == 1:
        executer_pont()
    else:
        executer_enfant(sys.argv[1], int(sys.argv[2]), float(sys.argv[3]))
