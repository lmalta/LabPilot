"""Contrôle passif du contexte hôte avant une collecte SMART."""

import re
from collections.abc import Callable
from enum import StrEnum

from .stockage_smart_budget import BudgetSmart, consultation_bornee


class EtatHoteSmart(StrEnum):
    PHYSIQUE_ATTESTE = "physique_atteste"
    VIRTUALISE = "virtualise"
    INDETERMINE = "indetermine"


_CPUINFO = "/proc/cpuinfo"
_DMI = ("/sys/class/dmi/id/sys_vendor", "/sys/class/dmi/id/product_name")
_INDICES_VIRTUELS = ("/sys/hypervisor/type", "/run/systemd/container", "/.dockerenv", "/run/.containerenv")
_MAX_CPUINFO = 256 * 1024
_MAX_INDICE = 256
_MARQUEURS_VM = re.compile(
    rb"\b(?:qemu|kvm|vmware|virtualbox|virtual machine|hyper-v|xen|bhyve|parallels|bochs|"
    rb"kubevirt|openstack|hvm domu|amazon ec2|google compute engine|ovirt|proxmox)\b",
    re.IGNORECASE,
)
_PLACEHOLDERS_DMI = frozenset({b"unknown", b"none", b"default string", b"not specified", b"to be filled by o.e.m."})

# Le fournisseur interne lit au plus limite + 1 octets. L'absence établie vaut None,
# une impossibilité de lecture lève OSError. Aucun fournisseur réel n'est raccordé ici.
LireIndiceHote = Callable[[str, int], bytes | None]


def _lire(lire_indice, chemin, limite, budget):
    try:
        if budget is not None and budget.racine is not None:
            valeur = budget.acquerir(lire_indice, "hote", chemin, limite)
        else:
            with consultation_bornee(budget):
                valeur = lire_indice(chemin, limite)
    except FileNotFoundError:
        return None, True
    except OSError:
        return None, False
    if valeur is None or (type(valeur) is bytes and len(valeur) <= limite):
        return valeur, True
    return None, False


def evaluer_hote_smart(
    lire_indice: LireIndiceHote, *, attestation_physique: bool = False, budget: BudgetSmart | None = None,
) -> EtatHoteSmart:
    """Combine les indices locaux avec une attestation du déploiement de confiance."""
    complet = True
    for chemin in _INDICES_VIRTUELS:
        valeur, lisible = _lire(lire_indice, chemin, _MAX_INDICE, budget)
        if valeur is not None:
            return EtatHoteSmart.VIRTUALISE
        complet &= lisible

    cpuinfo, lisible = _lire(lire_indice, _CPUINFO, _MAX_CPUINFO, budget)
    processeurs = re.findall(rb"^processor[ \t]*:[ \t]*([0-9]+)[ \t]*$", cpuinfo or b"", re.M)
    drapeaux = re.findall(rb"^flags[ \t]*:[ \t]*([^\n]*)$", cpuinfo or b"", re.M)
    if any(b"hypervisor" in ligne.split() for ligne in drapeaux):
        return EtatHoteSmart.VIRTUALISE
    # Une lecture incomplète ou un format CPU différent ne permettent pas de conclure.
    complet &= (lisible and bool(processeurs) and len(set(processeurs)) == len(processeurs) == len(drapeaux)
                and all(ligne.strip() for ligne in drapeaux))

    for chemin in _DMI:
        valeur, lisible = _lire(lire_indice, chemin, _MAX_INDICE, budget)
        if valeur and _MARQUEURS_VM.search(valeur):
            return EtatHoteSmart.VIRTUALISE
        description = (valeur or b"").strip()
        complet &= (lisible and bool(description) and description.isascii()
                    and all(32 <= octet <= 126 for octet in description)
                    and description.lower() not in _PLACEHOLDERS_DMI)

    if complet and attestation_physique is True:
        return EtatHoteSmart.PHYSIQUE_ATTESTE
    return EtatHoteSmart.INDETERMINE
