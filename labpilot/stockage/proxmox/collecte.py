"""GET fixes, sans découverte récursive ni interrogation de tous les nœuds."""

from labpilot.proxmox.proxmox_http import ErreurProxmox, TransportProxmox
from .assemblage import assembler
from .assemblage_invite import assembler_invite
from .validation import NOEUD, valider_inventaire, valider_vmid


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


def inventaire_stockage_invite_proxmox(vmid: int) -> dict:
    """Lit exclusivement la configuration courante d'un invité visible."""
    valider_vmid(vmid)
    # Le module réseau importe la configuration de l'agent. Le charger après validation.
    from labpilot.reseau.reseau_proxmox import _resoudre_invite

    cible = None
    try:
        transport = _transport()
        lignes = transport.lire_donnees("/api2/json/cluster/resources?type=vm", methode="GET")
        erreur = valider_inventaire(lignes)
        if erreur:
            return assembler_invite(vmid, erreur=erreur)
        try:
            cible = _resoudre_invite(vmid, lignes)
        except (RuntimeError, ValueError):
            return assembler_invite(vmid, erreur="invite_non_resolu")
        if not NOEUD.accepte(cible.noeud):
            return assembler_invite(vmid, erreur="structure_invalide")
        configuration = transport.lire_donnees(f"{cible.chemin}/config?current=1", methode="GET")
    except ErreurProxmox as erreur:
        return assembler_invite(vmid, cible, erreur=erreur.code)
    return assembler_invite(vmid, cible, configuration)
