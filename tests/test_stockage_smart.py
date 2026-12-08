"""L'éligibilité SMART est évaluée sur des observations et topologies synthétiques."""

import os
import stat
from dataclasses import replace
from types import SimpleNamespace

import pytest

from labpilot import stockage_blocs, stockage_local, stockage_smart_sysfs
from labpilot.stockage_linux_commun import BlocObserve
from labpilot.stockage_smart import EtatEligibilite, MotifEligibilite, identifier_smart, verifier_identite_smart


_BLOC = BlocObserve("8:0", "sda", "disk", False, False, frozenset())
_ENTREE = ("dev", "block", "8:0")
_PCI = ("devices", "pci0000:00", "0000:00:17.0")
_PORT = (*_PCI, "ata1")
_DISQUE = (*_PORT, "host0", "target0:0:0", "0:0:0:0", "block", "sda")
_CLASSE_PORT = (*_PORT, "ata_port", "ata1")
_CLASSE_ATA = (*_PORT, "link1", "dev1.0", "ata_device", "dev1.0")
_DISKSEQ = (*_DISQUE, "diskseq")


def _chemin(cible):
    return "/sys/" + "/".join(cible)


class SysfsSimule:
    def __init__(self):
        self.liens = {}
        self.dossiers = set()
        self.valeurs = {}
        self.dependants = set()
        self.attributs = set()
        self.noeud = SimpleNamespace(st_mode=stat.S_IFBLK, st_rdev=os.makedev(8, 0), st_dev=42, st_ino=5)
        self.appels = []

    def ajouter_lien(self, chemin, cible):
        self.liens[chemin] = _chemin(cible)
        self.dossiers.add(cible)

    def ajouter_disque(self, disque):
        self.ajouter_lien(_ENTREE, disque)
        self.valeurs[(*disque, "dev")] = b"8:0\n"

    def readlink(self, chemin):
        self.appels.append(("readlink", chemin))
        if chemin not in self.liens:
            raise FileNotFoundError("chemin-fictif-interne")
        return self.liens[chemin]

    def lstat(self, chemin):
        self.appels.append(("lstat", chemin))
        if chemin in self.liens:
            return SimpleNamespace(st_mode=stat.S_IFLNK)
        if chemin in self.dossiers:
            return SimpleNamespace(st_mode=stat.S_IFDIR)
        if chemin in self.attributs:
            return SimpleNamespace(st_mode=stat.S_IFREG)
        raise FileNotFoundError("chemin-fictif-interne")

    def lire(self, chemin):
        self.appels.append(("lire", chemin))
        if chemin not in self.valeurs:
            raise FileNotFoundError("chemin-fictif-interne")
        return self.valeurs[chemin]

    def non_vide(self, chemin):
        self.appels.append(("non_vide", chemin))
        return chemin in self.dependants

    def noeud_bloc(self, kname):
        self.appels.append(("noeud", kname))
        if self.noeud is None:
            raise FileNotFoundError("chemin-fictif-interne")
        return self.noeud


@pytest.fixture(autouse=True)
def interdire_acces_reels(monkeypatch, interdire_commandes_stockage):
    def interdit(*args, **kwargs):
        pytest.fail("L’accès Linux de production doit être remplacé par un simulacre.")

    monkeypatch.setattr(stockage_smart_sysfs, "os", SimpleNamespace(
        open=interdit, stat=interdit, readlink=interdit, scandir=interdit, read=interdit, close=interdit,
        fstat=interdit, O_RDONLY=os.O_RDONLY, O_NOFOLLOW=os.O_NOFOLLOW, O_NONBLOCK=os.O_NONBLOCK,
    ))


@pytest.fixture
def ata():
    fs = SysfsSimule()
    fs.ajouter_disque(_DISQUE)
    fs.liens[_ENTREE] = "../../" + "/".join(_DISQUE)
    fs.ajouter_lien((*_DISQUE, "device"), _DISQUE[:-2])
    fs.ajouter_lien((*_PCI, "driver"), ("bus", "pci", "drivers", "ahci"))
    fs.ajouter_lien(("class", "ata_port", "ata1"), _CLASSE_PORT)
    fs.ajouter_lien(("class", "ata_device", "dev1.0"), _CLASSE_ATA)
    fs.valeurs.update({_DISKSEQ: b"43\n", (*_CLASSE_PORT, "nr_pmp_links"): b"0\n", (*_CLASSE_ATA, "class"): b"ata\n"})
    return fs


@pytest.mark.parametrize("rotatif", [True, False], ids=["HDD", "SSD"])
def test_sata_direct_depuis_un_unique_lsblk(monkeypatch, ata, rotatif):
    appels = []
    ligne = {"name": "description", "kname": "sda", "maj:min": "8:0", "type": "disk", "size": 512, "rota": rotatif}

    def lsblk():
        appels.append("lsblk")
        return [ligne], None

    monkeypatch.setattr(stockage_blocs, "_collecter_lsblk", lsblk)
    sections, diagnostics, observations = stockage_blocs._observer_blocs(inclure_observations=True)
    assert appels == ["lsblk"] and diagnostics == []
    assert observations == (_BLOC,)
    assert sections["blocs"]["ressources"][0]["attributs"]["nom"]["valeur"] == "description"
    assert "kname" not in repr(sections) and "diskseq" not in repr(sections)
    resultat = identifier_smart(observations[0], acces=ata)
    assert (resultat.etat, resultat.motif) == (EtatEligibilite.ELIGIBLE, MotifEligibilite.ATA_DIRECT)
    assert resultat.identite is not None
    assert "diskseq" not in repr(resultat.identite)
    assert [argument for op, argument in ata.appels if op == "noeud"] == ["sda", "sda"]


@pytest.mark.parametrize("genre", ["part", "loop", "mpath", "dm", "lvm", "raid1", "rom"])
def test_exclusions_natives_sans_consultation(genre, ata):
    resultat = identifier_smart(replace(_BLOC, type_natif=genre), acces=ata)
    assert (resultat.etat, resultat.motif) == (EtatEligibilite.EXCLU, MotifEligibilite.TYPE_EXCLU)
    assert ata.appels == []


@pytest.mark.parametrize("modification,motif", [
    ({"kname": "../sda"}, "identite_incoherente"),
    ({"maj_min": "08:0"}, "identite_incoherente"),
    ({"maj_min": "8:0/sys"}, "identite_incoherente"),
    ({"topologie_incertaine": True}, "inventaire_incertain"),
    ({"adosse": True}, "inventaire_incertain"),
    ({"type_natif": None}, "type_inconnu"),
])
def test_preconditions_indeterminees_sans_consultation(ata, modification, motif):
    resultat = identifier_smart(replace(_BLOC, **modification), acces=ata)
    assert (resultat.etat, resultat.motif) == ("indetermine", motif)
    assert ata.appels == []


def test_disque_membre_multipath_identifie_par_lsblk(monkeypatch, ata):
    lignes = [{"kname": "sda", "maj:min": "8:0", "type": "disk", "children": [
        {"kname": "dm-0", "maj:min": "253:0", "type": "mpath"},
    ]}]
    monkeypatch.setattr(stockage_blocs, "_collecter_lsblk", lambda: (lignes, None))
    _, _, observations = stockage_blocs._observer_blocs(inclure_observations=True)
    disque = next(bloc for bloc in observations if bloc.type_natif == "disk")
    resultat = identifier_smart(disque, acces=ata)
    assert (resultat.etat, resultat.motif) == ("exclu", "couche_superposee")
    assert ata.appels == []


def test_collision_lsblk_et_incertitude_sur_les_blocs_restants(monkeypatch, ata):
    lignes = [{"kname": nom, "maj:min": identifiant, "type": "disk"} for nom, identifiant in (
        ("sda", "8:0"), ("sda", "8:16"), ("sdb", "8:32"),
    )]
    monkeypatch.setattr(stockage_blocs, "_collecter_lsblk", lambda: (lignes, None))
    sections, _, observations = stockage_blocs._observer_blocs(inclure_observations=True)
    assert sections["blocs"]["nombre_rejets"] == 2
    restant, = observations
    assert restant.maj_min == "8:32" and restant.topologie_incertaine
    assert identifier_smart(restant, acces=ata).motif == "inventaire_incertain"
    assert ata.appels == []


@pytest.mark.parametrize("type_disque,motif,etat", [
    ("virtio", "virtuel", "exclu"), ("virtuel", "virtuel", "exclu"), ("pvscsi", "virtuel", "exclu"),
    ("usb", "usb", "exclu"),
    ("raid", "raid_materiel", "exclu"), ("nvme", "nvme", "non_demande"),
    ("sas", "sas", "non_demande"), ("sas_stp", "sas_non_direct", "exclu"),
])
def test_transports_non_ata(type_disque, motif, etat):
    fs = SysfsSimule()
    ancetre = (*_PCI, "un-controleur")
    if type_disque == "virtuel":
        ancetre = ("devices", "virtual", "block")
    elif type_disque in {"virtio", "usb"}:
        fs.ajouter_lien((*ancetre, "subsystem"), ("bus", type_disque))
    elif type_disque in {"raid", "pvscsi"}:
        pilote = "megaraid_sas" if type_disque == "raid" else "vmw_pvscsi"
        fs.ajouter_lien((*_PCI, "driver"), ("bus", "pci", "drivers", pilote))
    elif type_disque == "nvme":
        ancetre = (*_PCI, "nvme", "nvme0")
        fs.ajouter_lien((*ancetre, "subsystem"), ("class", "nvme"))
    else:
        nom = "end_device-2:0"
        ancetre = (*_PCI, "host2", "port-2:0", nom)
        sas = (*ancetre, "sas_device", nom)
        fs.ajouter_lien(("class", "sas_device", nom), sas)
        fs.valeurs[(*sas, "target_port_protocols")] = b"ssp\n" if type_disque == "sas" else b"stp\n"
    fs.ajouter_disque((*ancetre, "sda"))
    resultat = identifier_smart(_BLOC, acces=fs)
    assert (resultat.etat, resultat.motif) == (etat, motif)
    assert all(operation != "noeud" for operation, _ in fs.appels)


def test_scsi_virtuel_sans_preuve_positive():
    fs = SysfsSimule()
    fs.ajouter_disque((*_PCI, "host0", "target0:0:0", "0:0:0:0", "block", "sda"))
    fs.valeurs[(*_PCI, "host0", "target0:0:0", "0:0:0:0", "block", "sda", "diskseq")] = b"43\n"
    resultat = identifier_smart(_BLOC, acces=fs)
    assert (resultat.etat, resultat.motif) == ("indetermine", "topologie_non_etablie")
    assert all(operation != "noeud" for operation, _ in fs.appels)


@pytest.mark.parametrize("cas,motif,etat", [
    ("holders", "couche_superposee", "exclu"), ("partition", "type_exclu", "exclu"),
    ("pilote", "topologie_non_etablie", "indetermine"), ("absence_port", "entree_absente", "indetermine"),
    ("faux_port_ata", "topologie_non_etablie", "indetermine"),
    ("multiplicateur", "multiplicateur_sata", "exclu"),
    ("nom", "identite_incoherente", "indetermine"), ("maj_min", "identite_incoherente", "indetermine"),
    ("noeud_absent", "entree_absente", "indetermine"), ("non_bloc", "identite_incoherente", "indetermine"),
    ("symlink_dev", "identite_incoherente", "indetermine"), ("rdev", "identite_incoherente", "indetermine"),
])
def test_recoupements_identite_et_topologie(ata, cas, motif, etat):
    bloc = _BLOC
    if cas == "holders":
        ata.dependants.add((*_DISQUE, "holders"))
    elif cas == "partition":
        ata.attributs.add((*_DISQUE, "partition"))
    elif cas == "pilote":
        ata.ajouter_lien((*_PCI, "driver"), ("bus", "pci", "drivers", "inconnu"))
    elif cas == "absence_port":
        del ata.liens[("class", "ata_port", "ata1")]
    elif cas == "faux_port_ata":
        ata.ajouter_lien(("class", "ata_port", "ata1"), ("devices", "autre", "ata1"))
    elif cas == "multiplicateur":
        ata.valeurs[(*_CLASSE_PORT, "nr_pmp_links")] = b"15\n"
    elif cas == "nom":
        bloc = replace(bloc, kname="sdb")
    elif cas == "maj_min":
        ata.valeurs[(*_DISQUE, "dev")] = b"8:16\n"
    elif cas == "noeud_absent":
        ata.noeud = None
    elif cas == "non_bloc":
        ata.noeud.st_mode = stat.S_IFREG
    elif cas == "symlink_dev":
        ata.noeud.st_mode = stat.S_IFLNK
    else:
        ata.noeud.st_rdev = os.makedev(8, 16)
    resultat = identifier_smart(bloc, acces=ata)
    assert (resultat.etat, resultat.motif) == (etat, motif)
    assert resultat.identite is None


@pytest.mark.parametrize("valeur", [None, b"0\n", b"043\n", b"-4\n", b"43", b"43 \n", b"18446744073709551616\n"])
def test_diskseq_absent_ou_invalide(ata, valeur):
    if valeur is None:
        del ata.valeurs[_DISKSEQ]
    else:
        ata.valeurs[_DISKSEQ] = valeur
    resultat = identifier_smart(_BLOC, acces=ata)
    assert (resultat.etat, resultat.motif) == ("indetermine", "diskseq_invalide")


def test_diskseq_change_pendant_la_consultation(ata, monkeypatch):
    lire = ata.lire
    valeurs = iter((b"43\n", b"44\n"))
    monkeypatch.setattr(ata, "lire", lambda chemin: next(valeurs) if chemin == _DISKSEQ else lire(chemin))
    assert identifier_smart(_BLOC, acces=ata).motif == "identite_incoherente"


@pytest.mark.parametrize("changement", ["diskseq", "noeud", "disparition", "topologie"])
def test_reverification_avant_ou_apres_future_collecte(ata, changement):
    identite = identifier_smart(_BLOC, acces=ata).identite
    assert identite is not None and verifier_identite_smart(identite, acces=ata)
    if changement == "diskseq":
        ata.valeurs[_DISKSEQ] = b"18446744073709551615\n"
        assert identifier_smart(_BLOC, acces=ata).etat == "eligible"
    elif changement == "noeud":
        ata.noeud.st_ino += 1
    elif changement == "topologie":
        ata.dependants.add((*_DISQUE, "holders"))
    else:
        del ata.liens[_ENTREE]
    assert not verifier_identite_smart(identite, acces=ata)


def test_inventaire_historique_ne_produit_pas_de_metadonnees(monkeypatch):
    monkeypatch.setattr(stockage_blocs, "_collecter_lsblk", lambda: (
        [{"name": "disque", "kname": "sda", "maj:min": "8:0", "type": "disk", "size": 512}], None,
    ))

    def interdit(*args, **kwargs):
        pytest.fail("L’inventaire historique ne demande pas les métadonnées SMART.")

    monkeypatch.setattr(stockage_blocs, "_observations_internes", interdit)
    resultat = stockage_local.etat_blocs_locaux()
    assert len(resultat["sections"]["blocs"]["ressources"]) == 1
    assert "smart" not in repr(resultat)
