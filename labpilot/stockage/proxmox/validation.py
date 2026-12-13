"""Formats admis pour les seuls champs publiés par les inventaires Proxmox."""

from ..stockage_contrats import FormatIdentifiant


NOEUD = FormatIdentifiant(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?", 1, 253)
STOCKAGE = FormatIdentifiant(r"[A-Za-z][A-Za-z0-9_.-]*[A-Za-z0-9]", 2, 128)
_CODE = FormatIdentifiant(r"[A-Za-z0-9][A-Za-z0-9_-]*", 1, 64)
_LISTES = {"noeuds_autorises": (NOEUD, 256), "contenus_autorises": (_CODE, 64)}


def valider_attribut(nom, valeur):
    if nom == "partage" and type(valeur) is bool:
        return valeur
    if nom == "type_stockage" and _CODE.accepte(valeur):
        return valeur
    if nom in _LISTES:
        format_, maximum = _LISTES[nom]
        if (type(valeur) is list and len(valeur) <= maximum
                and all(format_.accepte(item) for item in valeur)
                and len(set(valeur)) == len(valeur)
                and (nom != "contenus_autorises" or "none" not in valeur)):
            return sorted(valeur)
    raise ValueError("Attribut de stockage Proxmox invalide.")


def liste_declaree(nom, texte):
    if nom == "contenus_autorises" and texte == "none":
        return []
    if type(texte) is not str or len(texte) > 65536:
        raise ValueError("Liste de stockage Proxmox invalide.")
    return valider_attribut(nom, texte.split(","))


def indicateur(valeur):
    if type(valeur) in (bool, int) and valeur in (0, 1):
        return bool(valeur)
    raise ValueError("Indicateur Proxmox invalide.")


def valider_vmid(vmid):
    if type(vmid) is not int or not 100 <= vmid <= 999_999_999:
        raise ValueError("VMID Proxmox invalide.")


def valider_inventaire(lignes):
    if type(lignes) is not list:
        return "structure_invalide"
    if len(lignes) > 10_000:
        return "limite_collecte"
    # La route filtrée doit permettre de compter sans ambiguïté les occurrences du VMID.
    for ligne in lignes:
        if type(ligne) is not dict:
            return "structure_invalide"
        try:
            valider_vmid(ligne.get("vmid"))
        except ValueError:
            return "structure_invalide"
    return None


def valider_configuration_invite(configuration):
    if type(configuration) is not dict:
        return "structure_invalide"
    if len(configuration) > 1024:
        return "limite_collecte"
    if any(type(k) is not str or not k or len(k) > 128 for k in configuration):
        return "structure_invalide"
    return None
