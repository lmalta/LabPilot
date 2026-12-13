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
