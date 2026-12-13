"""Résultats fictifs produits par les contrats de production, sans collecte."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))

from labpilot.reseau.audit_mac_contrats import construire_audit_mac
from labpilot.reseau.reseau_contrats import construire_resultat_reseau


def connu(*lignes):
    return {"etat": "connu", "lignes": list(lignes)}


def couverture(recenses, **comptes):
    return {
        "recenses": recenses, "cibles_non_resolues": 0, "completes": recenses or 0,
        "partielles": 0, "indisponibles": 0, "non_tentees": 0, "interrompues": 0, **comptes,
    }


def occurrence(index, nb_invites, *, mac="02:00:5e:00:53:01", qualite="validee"):
    return {
        "vmid": 101 + index % nb_invites, "interface": f"net{index // nb_invites}",
        "type": "qemu", "noeud": "pve-exemple", "mac": mac, "qualite": qualite, "etat": "actif",
        **({"bridge": "vmbr0", "vlan": 20, "trunks": [30, 40], "link_down": False}
           if qualite == "validee" else {}),
    }


def audit(taille):
    invites = min(taille, 500)
    return construire_audit_mac(couverture(invites), [occurrence(i, invites) for i in range(taille)])


audits = {str(n): audit(n) for n in (1, 2, 10, 22, 100, 500, 1000)}
mixte = construire_audit_mac(
    couverture(25, completes=23, partielles=1, interrompues=1),
    [occurrence(i, 24) for i in range(22)] + [
        occurrence(22, 24, mac="02:00:5e:00:53:02", qualite="indice_ligne_rejetee"),
        occurrence(23, 24, mac="02:00:5e:00:53:02"),
    ],
    diagnostics=[{"source": "audit", "code": "budget_temps_atteint"},
                 {"source": "configuration_courante", "code": "lignes_rejetees", "vmid": 123, "nombre": 1}],
)
partiel_sans = construire_audit_mac(
    couverture(2, completes=1, interrompues=1), [occurrence(0, 1)],
    diagnostics=[{"source": "audit", "code": "budget_temps_atteint"}],
)
complet_incident = construire_audit_mac(
    couverture(2), [occurrence(i, 2) for i in range(2)],
    diagnostics=[{"source": "audit", "code": "collecte_interrompue"}],
)
indisponible = construire_audit_mac(
    couverture(None), [], diagnostics=[{"source": "inventaire", "code": "tls"}],
)
invite = construire_resultat_reseau(
    "inventaire_reseau_invite_proxmox", {"vmid": 101},
    {"configuration": {
        **connu(*({"cle": f"net{i}", "modele": "virtio"} for i in range(10))), "nombre_rejets": 2,
    }},
    type_invite="qemu", noeud_invite="pve-exemple",
)
local = construire_resultat_reseau("etat_reseau_local", {}, {
    "interfaces": {"etat": "indisponible", "diagnostics": ["commande_indisponible"]},
    "adresses": connu(), "routes_ipv4": connu(), "routes_ipv6": connu(),
})
noeud = construire_resultat_reseau("inventaire_reseau_noeud_proxmox", {"noeud": "pve-exemple"}, {
    nom: {"etat": "indisponible", "diagnostics": ["permissions"]} for nom in ("configuration", "activite")
})
observe = construire_resultat_reseau(
    "inventaire_reseau_invite_proxmox", {"vmid": 101, "observer": True},
    {"configuration": connu({"cle": "net0", "mac": "02:00:5e:00:53:01"}),
     "observation": connu({"nom": "ens3", "mac": "02:00:5e:00:53:01"})},
    type_invite="qemu", noeud_invite="pve-exemple",
    correspondances=[{"cle": "net0", "etat": "etablie", "interfaces_observees": ["ens3"]}],
)
print(json.dumps({
    "audits": audits, "mixte": mixte, "partiel_sans": partiel_sans,
    "complet_incident": complet_incident, "indisponible": indisponible,
    "invite": invite, "local": local, "noeud": noeud, "observe": observe,
}, allow_nan=False))
