"""GET fixes, sans découverte récursive ni interrogation de tous les nœuds."""

from labpilot.proxmox.proxmox_http import ErreurProxmox, TransportProxmox
from .assemblage import assembler
from .validation import NOEUD


def _transport():
    from labpilot.agent import tools

    return TransportProxmox(
        tools.PROXMOX_URL, tools.PROXMOX_TOKEN_ID, tools.PROXMOX_TOKEN_SECRET, tools.PROXMOX_CA_FILE,
    )


def _verifier_noeud(lignes, noeud):
    if type(lignes) is not list:
        return "structure_invalide"
    if len(lignes) > 256:
        return "limite_collecte"
    etats = {}
    for ligne in lignes:
        if type(ligne) is not dict or not NOEUD.accepte(ligne.get("node")):
            return "structure_invalide"
        nom, etat = ligne["node"], ligne.get("status")
        if nom in etats or etat not in ("online", "offline", "unknown"):
            return "structure_invalide"
        etats[nom] = etat
    if noeud not in etats:
        return "noeud_non_visible"
    return {"offline": "noeud_hors_ligne", "unknown": "etat_noeud_inconnu"}.get(etats[noeud])


def inventaire_stockage_proxmox() -> dict:
    """Configurations visibles dans le cluster, sans interrogation des nœuds."""
    try:
        lignes = _transport().lire_donnees("/api2/json/storage", methode="GET")
    except ErreurProxmox as erreur:
        return assembler(None, erreur=erreur.code)
    return assembler(None, lignes)


def etat_stockage_noeud_proxmox(noeud: str) -> dict:
    """État rapporté par un seul nœud visible et en ligne."""
    if not NOEUD.accepte(noeud):
        raise ValueError("Nom de nœud Proxmox invalide.")
    try:
        transport = _transport()
        erreur = _verifier_noeud(transport.lire_donnees("/api2/json/nodes", methode="GET"), noeud)
        if erreur:
            return assembler(noeud, erreur=erreur)
        lignes = transport.lire_donnees(f"/api2/json/nodes/{noeud}/storage", methode="GET")
    except ErreurProxmox as erreur:
        return assembler(noeud, erreur=erreur.code)
    return assembler(noeud, lignes)
