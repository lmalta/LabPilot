"""Lecture bornée des propriétés utiles, sans résolution des chemins ni des volumes."""

import re
from dataclasses import dataclass

from ..stockage_contrats import CAPACITE_MAX
from .validation import STOCKAGE


_BUS = {"ide": 4, "sata": 6, "scsi": 31, "virtio": 16, "efidisk": 1, "tpmstate": 1}
_INDEX = re.compile(r"(ide|sata|scsi|virtio|efidisk|tpmstate|mp|unused)([0-9]+)")
_CLOUD = re.compile(r"(?:vm-[0-9]+-)?cloudinit(?:\.(?:raw|qcow2?|qed|vmdk|cloop))?")
_TAILLE = re.compile(r"([0-9]+)(?:\.([0-9]+))?([KMGT](?:iB)?)?")
_MAX_LIGNE = 8192


@dataclass(frozen=True)
class Volume:
    emplacement: str
    source: str
    role: str | None
    stockage: str | None
    provision: int | None
    applicable: bool
    causes: frozenset[str]


def _octets(texte):
    match = _TAILLE.fullmatch(texte) if len(texte) <= 128 else None
    if not match:
        return None
    entier, fraction, unite = match.groups("")
    # Calcul rationnel exact, y compris au-delà de la précision d'un flottant.
    facteur = {"": 1, "K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}[unite.removesuffix("iB")]
    valeur, reste = divmod(int(entier + fraction) * facteur, 10 ** len(fraction))
    return valeur if not reste and valeur <= CAPACITE_MAX else None


def _chemin(texte):
    return texte.startswith("/") and not {"..", "."}.intersection(texte.split("/")) and "//" not in texte


def _source(texte, qemu):
    if qemu and texte == "none":
        return "lecteur_vide", None
    if qemu and texte == "cdrom":
        return "peripherique_declare", None
    if _chemin(texte) and texte != "/":
        if texte.startswith("/dev/"):
            return "peripherique_declare", None
        return ("fichier_hote" if qemu else "montage_bind"), None
    stockage, _, nom = texte.partition(":")
    # Le suffixe appartient au plugin. Ne pas imposer un alphabet de nom de fichier.
    if (STOCKAGE.accepte(stockage) and nom.strip()
            and not {"", ".", ".."}.intersection(nom.split("/"))):
        return "volume_gere", stockage
    raise ValueError("Source de volume invalide.")


def _proprietes(texte, qemu):
    options = {}
    causes = set()
    for element in texte.split(","):
        if not element.strip():
            continue
        cle, sep, valeur = element.partition("=")
        if not sep:
            cle, valeur = "volume", element
        if qemu and cle == "file":
            cle = "volume"
        if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]*", cle) or (not valeur and cle not in ("size", "media")):
            raise ValueError("Propriété invalide.")
        if cle in options:
            if cle == "volume":
                raise ValueError("Source ambiguë.")
            causes.add("option_dupliquee")
            valeur = None
        options[cle] = valeur
    return options, causes


def _role_qemu(cle, reference, options, causes):
    media = options.get("media")
    optique = reference in ("cdrom", "none")
    nom = reference.partition(":")[2]
    iso = reference.lower().endswith(".iso") or re.fullmatch(r"iso/[^/]+\.(?i:img)", nom)
    cloud = _CLOUD.fullmatch(reference.rsplit(":", 1)[-1].rsplit("/", 1)[-1])
    image_disque = not cloud and re.fullmatch(r"[0-9]+/[^/]+\.(?:qcow2?|raw|vmdk|qed|cloop)", nom)
    if (("media" in options and media not in ("disk", "cdrom"))
            or (media == "disk" and (optique or iso or cloud))
            or (cle.startswith("virtio") and (media == "cdrom" or optique or iso or cloud))
            or (media == "cdrom" and (image_disque or "format" in options
                                      or options.get("snapshot") in ("1", "on", "yes", "true")))):
        causes.add("media_incoherent")
        return None
    if cloud:
        return "cloud_init"
    if iso:
        return "iso"
    if media == "cdrom" or optique:
        return "lecteur_optique"
    return "disque"


def _analyser(cle, texte, qemu):
    if type(texte) is not str or not 0 < len(texte) <= _MAX_LIGNE or not texte.isprintable():
        raise ValueError("Configuration de volume invalide.")
    options, causes = _proprietes(texte, qemu)
    reference = options.get("volume", "")
    source, stockage = _source(reference, qemu)
    if cle.startswith("unused"):
        if source != "volume_gere":
            raise ValueError("Référence de volume inutilisé invalide.")
        role = "inutilise"
    elif not qemu:
        role = "racine" if cle == "rootfs" else "montage"
        if role == "montage" and not _chemin(options.get("mp") or ""):
            causes.add("destination_invalide")
    elif cle in ("efidisk0", "tpmstate0"):
        role = "efi" if cle == "efidisk0" else "tpm"
    else:
        role = _role_qemu(cle, reference, options, causes)
    if "media" in options and (not qemu or role in ("efi", "tpm", "inutilise")):
        causes.add("media_incoherent")
    applicable = source in ("volume_gere", "fichier_hote") and role not in ("iso", "lecteur_optique")
    provision = None
    if applicable and role is not None:
        if "size" not in options:
            causes.add("taille_absente")
        else:
            provision = _octets(options["size"] or "")
            if provision is None:
                causes.add("taille_invalide")
    return Volume(cle, source, role, stockage, provision, applicable, frozenset(causes))


def analyser(configuration, type_invite):
    """Un emplacement canonique représente une déclaration, jamais un volume physique unique."""
    qemu = type_invite == "qemu"
    limites = {**(_BUS if qemu else {"mp": 256}), "unused": 256}
    volumes = []
    rejets = 0
    for cle, texte in configuration.items():
        if qemu and cle == "cdrom":
            cle = "ide2"
        if qemu and cle == "ide2" and "cdrom" in configuration and "ide2" in configuration:
            rejets += 1
            continue
        index = _INDEX.fullmatch(cle)
        if index:
            bus, numero = index.groups()
            if bus not in limites:
                continue
            if len(numero) > 3 or str(int(numero)) != numero or int(numero) >= limites[bus]:
                rejets += 1
                continue
        elif qemu or cle != "rootfs":
            continue
        try:
            volumes.append(_analyser(cle, texte, qemu))
        except ValueError:
            rejets += 1
    return volumes, rejets
