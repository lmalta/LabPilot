"""Inventaires Proxmox en lecture seule, hors catalogue."""

from .collecte import etat_stockage_noeud_proxmox, inventaire_stockage_invite_proxmox, inventaire_stockage_proxmox

from .collecte_archives import inventaire_sauvegardes_proxmox
from .collecte_historique import historique_sauvegardes_proxmox
from .invites_sauvegardes import inventaire_invites_sauvegardes_proxmox
from .sauvegardes import inventaire_taches_sauvegarde_proxmox

__all__ = [
    "historique_sauvegardes_proxmox",
    "inventaire_stockage_proxmox", "etat_stockage_noeud_proxmox",
    "inventaire_stockage_invite_proxmox", "inventaire_taches_sauvegarde_proxmox",
    "inventaire_sauvegardes_proxmox", "inventaire_invites_sauvegardes_proxmox",
]
