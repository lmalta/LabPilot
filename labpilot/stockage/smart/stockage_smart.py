"""Identification passive des disques susceptibles d'être observés via SMART."""

import os
import re
import stat
from dataclasses import dataclass, field
from enum import StrEnum

from labpilot.stockage.linux.stockage_blocs import _TYPES, _identifiant_bloc, _nom
from labpilot.stockage.linux.stockage_linux_commun import BlocObserve
from .stockage_smart_budget import BudgetSmart
from .stockage_smart_sysfs import Consultation, TopologieInvalide


_DISKSEQ = re.compile(rb"[1-9][0-9]{0,19}\n")
_PCI_RACINE = re.compile(r"pci[0-9a-f]{4}:[0-9a-f]{2}")
_PCI_ADRESSE = re.compile(r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]")
_PILOTE_ATA = ("bus", "pci", "drivers", "ahci")
_PILOTES_RAID = frozenset({"megaraid_sas", "hpsa", "smartpqi", "aacraid", "arcmsr", "3w-9xxx", "3w-sas", "cciss"})
_TYPES_COMPOSITES = frozenset({"multipath", "device_mapper", "raid_logiciel"})
_BUS_VIRTUELS = frozenset({"virtio", "vmbus", "xen"})
_PILOTES_VIRTUELS = frozenset({"virtio_blk", "virtio_scsi", "virtio-pci", "hv_storvsc", "xen-blkfront", "vmw_pvscsi"})


class EtatEligibilite(StrEnum):
    ELIGIBLE = "eligible"
    EXCLU = "exclu"
    NON_DEMANDE = "non_demande"
    INDETERMINE = "indetermine"


class MotifEligibilite(StrEnum):
    ATA_DIRECT = "ata_direct"
    TYPE_EXCLU = "type_exclu"
    TYPE_INCONNU = "type_inconnu"
    IDENTITE_INCOHERENTE = "identite_incoherente"
    INVENTAIRE_INCERTAIN = "inventaire_incertain"
    COUCHE_SUPERPOSEE = "couche_superposee"
    VIRTUEL = "virtuel"
    USB = "usb"
    RAID_MATERIEL = "raid_materiel"
    SAS = "sas"
    NVME = "nvme"
    SAS_NON_DIRECT = "sas_non_direct"
    MULTIPLICATEUR_SATA = "multiplicateur_sata"
    TOPOLOGIE_NON_ETABLIE = "topologie_non_etablie"
    DISKSEQ_INVALIDE = "diskseq_invalide"
    ENTREE_ABSENTE = "entree_absente"
    ACCES_REFUSE = "acces_refuse"
    CONSULTATION_INVALIDE = "consultation_invalide"


@dataclass(frozen=True)
class IdentiteSmart:
    """Instantané interne pour revérifier le périphérique autour d'une future commande."""

    bloc: BlocObserve
    _chemin_sysfs: tuple[str, ...] = field(repr=False)
    _diskseq: int = field(repr=False)
    _noeud: tuple[int, int, int] = field(repr=False)


@dataclass(frozen=True)
class EligibiliteSmart:
    etat: EtatEligibilite
    motif: MotifEligibilite
    identite: IdentiteSmart | None = field(default=None, repr=False)


def _etat_topologique(consultation, chemin):
    if chemin[:2] == ("devices", "virtual"):
        return EligibiliteSmart(EtatEligibilite.EXCLU, MotifEligibilite.VIRTUEL)
    for profondeur in range(2, len(chemin)):
        ancetre = chemin[:profondeur]
        sous_systeme = consultation.lien((*ancetre, "subsystem"), racines={"bus", "class"}, facultatif=True)
        if sous_systeme == ("bus", "usb"):
            return EligibiliteSmart(EtatEligibilite.EXCLU, MotifEligibilite.USB)
        if sous_systeme and len(sous_systeme) == 2 and sous_systeme[0] == "bus" and sous_systeme[1] in _BUS_VIRTUELS:
            return EligibiliteSmart(EtatEligibilite.EXCLU, MotifEligibilite.VIRTUEL)
        pilote = consultation.lien((*ancetre, "driver"), racines={"bus"}, facultatif=True)
        if pilote and len(pilote) == 4 and pilote[2] == "drivers":
            if pilote[3] in _PILOTES_RAID:
                return EligibiliteSmart(EtatEligibilite.EXCLU, MotifEligibilite.RAID_MATERIEL)
            if pilote[3] in _PILOTES_VIRTUELS:
                return EligibiliteSmart(EtatEligibilite.EXCLU, MotifEligibilite.VIRTUEL)
        if sous_systeme == ("class", "nvme"):
            return EligibiliteSmart(EtatEligibilite.NON_DEMANDE, MotifEligibilite.NVME)
        if re.fullmatch(r"end_device-[0-9]+(?::[0-9]+){1,2}", ancetre[-1]):
            nom = ancetre[-1]
            cible = consultation.lien(("class", "sas_device", nom), racines={"devices"}, facultatif=True)
            if cible == (*ancetre, "sas_device", nom):
                if consultation.lire((*cible, "target_port_protocols")) == b"ssp\n":
                    return EligibiliteSmart(EtatEligibilite.NON_DEMANDE, MotifEligibilite.SAS)
                return EligibiliteSmart(EtatEligibilite.EXCLU, MotifEligibilite.SAS_NON_DIRECT)
    return None


def _topologie_ata(consultation, chemin):
    # Schéma volontairement étroit : PCI/AHCI, libata, C:T:L = 0:0:0, SATA sans PM.
    if len(chemin) < 9 or not _PCI_RACINE.fullmatch(chemin[1]):
        return MotifEligibilite.TOPOLOGIE_NON_ETABLIE
    port, hote, cible, lun, groupe, _ = chemin[-6:]
    indice_port = re.fullmatch(r"ata([1-9][0-9]{0,9})", port)
    indice_hote = re.fullmatch(r"host([0-9]{1,10})", hote)
    if not indice_port or not indice_hote or groupe != "block" or not all(
        _PCI_ADRESSE.fullmatch(composant) for composant in chemin[2:-6]
    ):
        return MotifEligibilite.TOPOLOGIE_NON_ETABLIE
    numero_hote = indice_hote[1]
    if cible != f"target{numero_hote}:0:0" or lun != f"{numero_hote}:0:0:0":
        return MotifEligibilite.TOPOLOGIE_NON_ETABLIE

    controleur, port_sysfs = chemin[:-6], chemin[:-5]
    if consultation.lien((*controleur, "driver"), racines={"bus"}, facultatif=True) != _PILOTE_ATA:
        return MotifEligibilite.TOPOLOGIE_NON_ETABLIE
    if consultation.lien((*chemin, "device"), racines={"devices"}) != chemin[:-2]:
        return MotifEligibilite.IDENTITE_INCOHERENTE
    classe_port = consultation.lien(("class", "ata_port", port), racines={"devices"})
    if classe_port != (*port_sysfs, "ata_port", port):
        return MotifEligibilite.TOPOLOGIE_NON_ETABLIE
    liens_pmp = consultation.lire((*classe_port, "nr_pmp_links"))
    if liens_pmp != b"0\n":
        if re.fullmatch(rb"[1-9][0-9]*\n", liens_pmp):
            return MotifEligibilite.MULTIPLICATEUR_SATA
        return MotifEligibilite.TOPOLOGIE_NON_ETABLIE
    numero_port = indice_port[1]
    appareil = f"dev{numero_port}.0"
    classe_appareil = consultation.lien(("class", "ata_device", appareil), racines={"devices"})
    if classe_appareil != (*port_sysfs, f"link{numero_port}", appareil, "ata_device", appareil):
        return MotifEligibilite.TOPOLOGIE_NON_ETABLIE
    if consultation.lire((*classe_appareil, "class")) != b"ata\n":
        return MotifEligibilite.TOPOLOGIE_NON_ETABLIE
    return MotifEligibilite.ATA_DIRECT


def _lire_diskseq(consultation, chemin):
    try:
        valeur = consultation.lire((*chemin, "diskseq"))
    except FileNotFoundError:
        return None
    if not _DISKSEQ.fullmatch(valeur):
        return None
    numero = int(valeur)
    return numero if numero < 2**64 else None


def _lire_noeud(consultation, bloc):
    noeud = consultation.noeud_bloc(bloc.kname)
    if not stat.S_ISBLK(noeud.st_mode) or f"{os.major(noeud.st_rdev)}:{os.minor(noeud.st_rdev)}" != bloc.maj_min:
        return None
    return noeud.st_dev, noeud.st_ino, noeud.st_rdev


def _identifier(consultation, bloc):
    if bloc.type_natif != "disk":
        if bloc.type_natif in _TYPES:
            return EligibiliteSmart(EtatEligibilite.EXCLU, MotifEligibilite.TYPE_EXCLU)
        return EligibiliteSmart(EtatEligibilite.INDETERMINE, MotifEligibilite.TYPE_INCONNU)
    if _nom(bloc.kname) is None or _identifiant_bloc(bloc.maj_min) is None:
        return EligibiliteSmart(EtatEligibilite.INDETERMINE, MotifEligibilite.IDENTITE_INCOHERENTE)
    if any(_TYPES.get(genre) in _TYPES_COMPOSITES for genre in bloc.types_dependants):
        return EligibiliteSmart(EtatEligibilite.EXCLU, MotifEligibilite.COUCHE_SUPERPOSEE)
    if bloc.topologie_incertaine or bloc.adosse:
        return EligibiliteSmart(EtatEligibilite.INDETERMINE, MotifEligibilite.INVENTAIRE_INCERTAIN)

    lien = ("dev", "block", bloc.maj_min)
    chemin = consultation.lien(lien, racines={"devices"})
    attendu = f"{bloc.maj_min}\n".encode("ascii")
    if chemin[-1] != bloc.kname or consultation.lire((*chemin, "dev")) != attendu:
        return EligibiliteSmart(EtatEligibilite.INDETERMINE, MotifEligibilite.IDENTITE_INCOHERENTE)
    if consultation.existe((*chemin, "partition")):
        return EligibiliteSmart(EtatEligibilite.EXCLU, MotifEligibilite.TYPE_EXCLU)
    if consultation.a_des_dependants(chemin):
        return EligibiliteSmart(EtatEligibilite.EXCLU, MotifEligibilite.COUCHE_SUPERPOSEE)
    non_ata = _etat_topologique(consultation, chemin)
    if non_ata is not None:
        return non_ata

    diskseq = _lire_diskseq(consultation, chemin)
    if diskseq is None:
        return EligibiliteSmart(EtatEligibilite.INDETERMINE, MotifEligibilite.DISKSEQ_INVALIDE)
    motif = _topologie_ata(consultation, chemin)
    if motif == MotifEligibilite.MULTIPLICATEUR_SATA:
        return EligibiliteSmart(EtatEligibilite.EXCLU, motif)
    if motif != MotifEligibilite.ATA_DIRECT:
        return EligibiliteSmart(EtatEligibilite.INDETERMINE, motif)

    noeud = _lire_noeud(consultation, bloc)
    if (
        noeud is None
        or consultation.lien(lien, racines={"devices"}) != chemin
        or consultation.lire((*chemin, "dev")) != attendu
        or _lire_diskseq(consultation, chemin) != diskseq
        or _lire_noeud(consultation, bloc) != noeud
    ):
        return EligibiliteSmart(EtatEligibilite.INDETERMINE, MotifEligibilite.IDENTITE_INCOHERENTE)
    identite = IdentiteSmart(bloc, chemin, diskseq, noeud)
    return EligibiliteSmart(EtatEligibilite.ELIGIBLE, motif, identite)


def identifier_smart(bloc: BlocObserve, *, acces, budget: BudgetSmart | None = None) -> EligibiliteSmart:
    """Évalue une observation lsblk avec un accès passif fourni explicitement."""
    try:
        return _identifier(Consultation(acces, budget), bloc)
    except PermissionError:
        return EligibiliteSmart(EtatEligibilite.INDETERMINE, MotifEligibilite.ACCES_REFUSE)
    except FileNotFoundError:
        return EligibiliteSmart(EtatEligibilite.INDETERMINE, MotifEligibilite.ENTREE_ABSENTE)
    except OSError:
        return EligibiliteSmart(EtatEligibilite.INDETERMINE, MotifEligibilite.CONSULTATION_INVALIDE)


def verifier_identite_smart(identite: IdentiteSmart, *, acces, budget: BudgetSmart | None = None) -> bool:
    """Refait les vérifications, sans garantie atomique sur une ouverture ultérieure."""
    actuelle = identifier_smart(identite.bloc, acces=acces, budget=budget)
    return actuelle.identite == identite
