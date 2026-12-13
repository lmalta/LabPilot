"""L'éligibilité SMART est évaluée sur des observations et topologies synthétiques."""

import os
import stat
from dataclasses import replace
from types import SimpleNamespace

import pytest

from labpilot.stockage.linux import stockage_blocs, stockage_local
from labpilot.stockage.smart import stockage_smart_sysfs
from labpilot.stockage.stockage_budget import AcquisitionInterdite, BudgetStockage
from labpilot.stockage.linux.stockage_linux_commun import BlocObserve
from labpilot.stockage.smart.stockage_smart import EtatEligibilite, MotifEligibilite, identifier_smart, verifier_identite_smart
from labpilot.stockage.smart.stockage_smart_budget import BudgetSmart, BudgetSmartEpuise, LecturePassive, ViolationFournisseurSmart
from labpilot.stockage.smart.stockage_smart_hote import EtatHoteSmart, evaluer_hote_smart
from labpilot.stockage.smart.stockage_smart_sysfs import AccesSysfs, Consultation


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


def _budget(volume=8192, horloge=lambda: 0):
    return BudgetSmart(racine=BudgetStockage.creer(capacite=volume, horloge=horloge))


@pytest.fixture
def borne(ata):
    ata.lectures = []
    ata.indices = {"/proc/cpuinfo": b"processor : 0\nflags : fpu\n",
                   "/sys/class/dmi/id/sys_vendor": b"OEM", "/sys/class/dmi/id/product_name": b"PC"}

    def lire(operation, chemin, *, limite):
        assert limite > 0
        if operation == "readlink":
            source = ata.liens[chemin].encode() if chemin in ata.liens else None
        elif operation == "non_vide":
            source = b"dm-0" if chemin in ata.dependants else b""
        else:
            source = (ata.indices if operation == "hote" else ata.valeurs).get(chemin)
        if source is None:
            return LecturePassive(b"", "absent")
        morceau = source[:limite]
        ata.lectures.append((operation, chemin, limite, len(morceau)))
        return LecturePassive(morceau, "complet" if len(source) <= limite else "tronque")

    ata.acquerir_borne = lire
    return ata


def test_identite_bornee_et_repetee(borne):
    budget = _budget()
    budget.racine.consommer(57)
    identite = identifier_smart(_BLOC, acces=borne, budget=budget).identite
    assert identite and verifier_identite_smart(identite, acces=borne, budget=budget)
    assert sum(c == _DISKSEQ for _, c, _, _ in borne.lectures) == 4
    assert budget.racine.octets_consommes == 57 + sum(n for _, _, _, n in borne.lectures)
    borne.dependants.add((*_DISQUE, "holders"))
    assert not verifier_identite_smart(identite, acces=borne, budget=budget)
    assert borne.lectures[-1] == ("non_vide", (*_DISQUE, "holders"), 1025, 4)
    assert budget.racine.octets_consommes == 57 + sum(n for _, _, _, n in borne.lectures)


@pytest.mark.parametrize("volume", [2, 3])
def test_diskseq_epuisement_exact(borne, volume):
    budget = _budget(volume)
    consultation = Consultation(borne, budget)
    if volume == 2:
        with pytest.raises(BudgetSmartEpuise, match="volume"):
            consultation.lire(_DISKSEQ)
    else:
        assert consultation.lire(_DISKSEQ) == b"43\n"
    with pytest.raises(BudgetSmartEpuise, match="volume"):
        consultation.lire(_DISKSEQ)
    assert borne.lectures == [("lire", _DISKSEQ, volume, volume)]
    assert budget.racine.octets_restants == 0


@pytest.mark.parametrize("cible", ["../hors", "/etc/prive", "/sys/devices/é", "x" * 1026])
def test_lien_invalide_debite(borne, cible):
    borne.liens[_ENTREE] = cible
    budget = _budget()
    assert identifier_smart(_BLOC, acces=borne, budget=budget).identite is None
    assert not borne.appels and budget.racine.octets_consommes == min(1025, len(cible.encode()))


@pytest.mark.parametrize("operation", ["readlink", "lire", "non_vide"])
@pytest.mark.parametrize("etat", ["tronque", "erreur"])
def test_fragments_inutilisables(borne, operation, etat):
    lire = borne.acquerir_borne

    def fragment(op, chemin, *, limite):
        resultat = lire(op, chemin, limite=limite)
        return LecturePassive(resultat.octets, etat) if op == operation else resultat

    borne.acquerir_borne = fragment
    budget = _budget()
    assert identifier_smart(_BLOC, acces=borne, budget=budget).identite is None
    assert borne.lectures[-1][0] == operation
    assert budget.racine.octets_consommes == sum(n for _, _, _, n in borne.lectures)


def test_hote_borne(borne):
    budget = _budget(300000)
    assert evaluer_hote_smart(borne, attestation_physique=True, budget=budget) == EtatHoteSmart.PHYSIQUE_ATTESTE
    assert [limite for _, _, limite, _ in borne.lectures] == [262145, 257, 257]
    borne.indices["/sys/class/dmi/id/product_name"] = b"x" * 258
    assert evaluer_hote_smart(borne, attestation_physique=True, budget=budget) == EtatHoteSmart.INDETERMINE
    assert budget.racine.octets_consommes == sum(n for _, _, _, n in borne.lectures)


def test_expiration_pendant_acquisition(borne):
    temps = [0]
    budget = _budget(horloge=lambda: temps[0])

    def lire(*args, **kwargs):
        temps[0] = 4
        return LecturePassive(b"abc", "erreur")

    borne.acquerir_borne = lire
    with pytest.raises(BudgetSmartEpuise):
        evaluer_hote_smart(borne, budget=budget)
    assert budget.racine.octets_consommes == 3


@pytest.mark.parametrize("volume", [5, 100])
def test_violation_non_masquee(borne, volume):
    budget = _budget(volume)
    borne.acquerir_borne = lambda *a, **k: LecturePassive(b"prive" * 7, "complet")
    with pytest.raises(ViolationFournisseurSmart) as erreur:
        Consultation(borne, budget).lire(_DISKSEQ)
    assert "prive" not in str(erreur.value)
    assert budget.racine.compteur_fiable is (volume >= 35)
    if volume >= 35:
        assert budget.racine.octets_consommes == 35
    else:
        assert budget.racine._compteur.consommes == 0
        with pytest.raises(AcquisitionInterdite):
            _ = budget.racine.octets_consommes


def test_refus_non_borne(ata):
    with pytest.raises(ViolationFournisseurSmart):
        Consultation(ata, _budget())
    with pytest.raises(ViolationFournisseurSmart):
        Consultation(AccesSysfs(), _budget())
    with pytest.raises(ViolationFournisseurSmart):
        evaluer_hote_smart(lambda *a: pytest.fail("Accès interdit"), budget=_budget())


def test_lien_tronque_avant_recoupement(borne):
    budget = _budget(8)
    with pytest.raises(BudgetSmartEpuise, match="volume"):
        identifier_smart(_BLOC, acces=borne, budget=budget)
    assert borne.lectures == [("readlink", _ENTREE, 8, 8)]
    assert not borne.appels and budget.racine.octets_restants == 0


@pytest.mark.parametrize("incident,connu", [
    (OSError("prive"), None), (FileNotFoundError(), None), (ValueError(), None),
    (None, None), (LecturePassive(None, "complet"), None),
    (LecturePassive(b"abc", "invalide"), 3), (LecturePassive(b"x", "absent"), 1),
])
def test_incident_prioritaire_et_terminal(borne, incident, connu):
    temps = [0]
    budget = _budget(horloge=lambda: temps[0])
    vue = budget.racine.secondaire(2)
    consultation = Consultation(borne, budget)
    appels = []

    def lire(*args, **kwargs):
        appels.append(1)
        temps[0] = 5
        if isinstance(incident, Exception):
            raise incident
        return incident

    borne.acquerir_borne = lire
    with pytest.raises(ViolationFournisseurSmart) as erreur:
        evaluer_hote_smart(borne, budget=budget)
    assert "prive" not in str(erreur.value)
    assert vue.compteur_fiable is (connu is not None)
    if connu is not None:
        assert vue.octets_consommes == connu
    with pytest.raises(AcquisitionInterdite):
        consultation.lire(_DISKSEQ)
    with pytest.raises(AcquisitionInterdite):
        BudgetSmart(racine=vue).verifier_acquisition()
    assert appels == [1]


def test_erreur_partielle_declaree_sans_violation(borne):
    budget = _budget()
    borne.acquerir_borne = lambda *a, **k: LecturePassive(b"abc", "erreur")
    with pytest.raises(OSError):
        Consultation(borne, budget).lire(_DISKSEQ)
    budget.verifier_acquisition()
    assert budget.racine.compteur_fiable and budget.racine.octets_consommes == 3


def test_interruption_fournisseur_preservee(borne):
    budget = _budget()

    def interrompre(*args, **kwargs):
        raise KeyboardInterrupt

    borne.acquerir_borne = interrompre
    with pytest.raises(KeyboardInterrupt):
        Consultation(borne, budget).lire(_DISKSEQ)
    assert not budget.racine.compteur_fiable
    with pytest.raises(AcquisitionInterdite):
        budget.racine.verifier()


def test_interruption_resolution_fournisseur():
    budget = _budget()

    class Fournisseur:
        @property
        def acquerir_borne(self):
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        Consultation(Fournisseur(), budget)
    assert not budget.racine.compteur_fiable
    with pytest.raises(AcquisitionInterdite):
        budget.verifier()


@pytest.mark.parametrize("phase", ["resolution", "execution"])
def test_arret_metadonnees_prioritaire(borne, phase):
    temps = [0]
    appels = []
    budget = _budget(horloge=lambda: temps[0])

    class Fournisseur:
        acquerir_borne = staticmethod(borne.acquerir_borne)

        @property
        def lstat(self):
            temps[0] = 5
            if phase == "resolution":
                budget.racine.signaler_violation(volume_inconnu=False)
            return self.lire

        def lire(self, chemin):
            appels.append(chemin)
            raise KeyboardInterrupt

    consultation = Consultation(Fournisseur(), budget)
    with pytest.raises(AcquisitionInterdite if phase == "resolution" else KeyboardInterrupt):
        consultation.existe(_ENTREE)
    assert appels == ([] if phase == "resolution" else [_ENTREE])
    assert budget.racine.compteur_fiable
    with pytest.raises(AcquisitionInterdite):
        consultation.noeud_bloc("sda")
    with pytest.raises(AcquisitionInterdite):
        budget.verifier()
