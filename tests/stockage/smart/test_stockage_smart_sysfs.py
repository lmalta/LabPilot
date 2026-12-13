"""Confinement sysfs testé exclusivement avec des opérations Linux simulées."""

import errno
import os
import stat
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from labpilot.stockage.smart import stockage_smart_sysfs as sysfs
from labpilot.stockage.linux.stockage_linux_commun import BlocObserve
from labpilot.stockage.smart.stockage_smart import identifier_smart


_BLOC = BlocObserve("8:0", "sda", "disk", False, False, frozenset())
_ENTREE = ("dev", "block", "8:0")
_DISQUE = ("devices", "pci0000:00", "0000:00:17.0", "ata1", "host0", "target0:0:0", "0:0:0:0", "block", "sda")


@pytest.fixture
def linux(monkeypatch, interdire_commandes_stockage):
    """Les primitives OS du module sont toutes remplacées, sans fichier temporaire."""
    faux = SimpleNamespace(O_RDONLY=os.O_RDONLY, O_NOFOLLOW=os.O_NOFOLLOW, O_NONBLOCK=os.O_NONBLOCK)
    for nom in ("open", "stat", "readlink", "scandir", "read", "close", "fstat"):
        setattr(faux, nom, Mock(side_effect=AssertionError(f"Appel imprévu de {nom}.")))
    monkeypatch.setattr(sysfs, "os", faux)
    return faux


@pytest.mark.parametrize("lien", [
    "/etc/hors-racine", "/sys/../autre", "/sys/devices/leurre/../disk",
    "../../../devices/sda", "../../devices/leurre/../disk", "/sys/class/ata_port/ata1",
    "/sys/devices/" + "/".join(["profondeur"] * 25),
    "/sys/devices/" + "/".join(["a" * 100] * 11),
    "/sys/devices/segment//disk", "/sys/devices/segment/./disk",
])
def test_cibles_interdites_non_consultees(linux, lien):
    acces = Mock(spec=sysfs.AccesSysfs)
    acces.readlink.return_value = lien
    resultat = identifier_smart(_BLOC, acces=acces)
    assert (resultat.etat, resultat.motif) == ("indetermine", "consultation_invalide")
    assert acces.mock_calls == [call.readlink(_ENTREE)]
    linux.open.assert_not_called()


@pytest.mark.parametrize("cible", [_ENTREE, _DISQUE])
def test_cycle_ou_second_lien_ne_sont_pas_suivis(linux, cible):
    acces = Mock(spec=sysfs.AccesSysfs)
    acces.readlink.return_value = "/sys/" + "/".join(cible)
    acces.lstat.return_value = SimpleNamespace(st_mode=stat.S_IFLNK)
    assert identifier_smart(_BLOC, acces=acces).motif == "consultation_invalide"
    assert acces.readlink.call_count == 1
    acces.noeud_bloc.assert_not_called()


@pytest.mark.parametrize("erreur,motif", [
    (PermissionError("MARQUEUR_PRIVE"), "acces_refuse"),
    (FileNotFoundError("MARQUEUR_PRIVE"), "entree_absente"),
    (OSError("MARQUEUR_PRIVE"), "consultation_invalide"),
])
def test_exceptions_assainies(linux, erreur, motif):
    acces = Mock(spec=sysfs.AccesSysfs)
    acces.readlink.side_effect = erreur
    resultat = identifier_smart(_BLOC, acces=acces)
    assert resultat.motif == motif and "MARQUEUR_PRIVE" not in repr(resultat)
    acces.noeud_bloc.assert_not_called()


def test_limite_sur_nombre_de_consultations(linux):
    acces = Mock(spec=sysfs.AccesSysfs)
    acces.lstat.side_effect = FileNotFoundError
    consultation = sysfs.Consultation(acces)
    for _ in range(128):
        assert not consultation.existe((*_DISQUE, "partition"))
    with pytest.raises(sysfs.TopologieInvalide):
        consultation.existe((*_DISQUE, "partition"))
    assert acces.lstat.call_count == 128


def test_valeur_sysfs_trop_longue(linux):
    acces = Mock(spec=sysfs.AccesSysfs)
    acces.readlink.return_value = "/sys/" + "/".join(_DISQUE)
    acces.lstat.return_value = SimpleNamespace(st_mode=stat.S_IFDIR)
    acces.lire.return_value = b"8:0\n" * 20
    assert identifier_smart(_BLOC, acces=acces).motif == "consultation_invalide"
    acces.noeud_bloc.assert_not_called()


def test_adaptateur_refuse_un_ancetre_symbolique(linux):
    linux.open.side_effect = [10, 11, OSError(errno.ENOTDIR, "symbolique")]
    linux.close.side_effect = None
    with pytest.raises(OSError):
        sysfs.AccesSysfs().lstat(("devices", "symlink", "sda"))
    assert linux.open.call_args_list == [
        call("/sys", sysfs._DRAPEAUX_DOSSIER),
        call("devices", sysfs._DRAPEAUX_DOSSIER, dir_fd=10),
        call("symlink", sysfs._DRAPEAUX_DOSSIER, dir_fd=11),
    ]
    assert linux.close.call_args_list == [call(10), call(11)]
    linux.stat.assert_not_called()


def test_adaptateur_dev_effectue_uniquement_un_lstat_sur_le_noeud(linux):
    linux.open.side_effect = None
    linux.open.return_value = 10
    linux.close.side_effect = None
    linux.stat.side_effect = None
    linux.stat.return_value = SimpleNamespace(st_mode=stat.S_IFLNK)
    assert sysfs.AccesSysfs().noeud_bloc("sda").st_mode == stat.S_IFLNK
    linux.open.assert_called_once_with("/dev", sysfs._DRAPEAUX_DOSSIER)
    linux.stat.assert_called_once_with("sda", dir_fd=10, follow_symlinks=False)
    linux.close.assert_called_once_with(10)


def test_adaptateur_rejette_un_attribut_non_passif_avant_toute_ouverture(linux):
    with pytest.raises(sysfs.TopologieInvalide):
        sysfs.AccesSysfs().lire((*_DISQUE, "model"))
    linux.open.assert_not_called()


def test_adaptateur_ne_suit_pas_un_fichier_attribut_symbolique(linux):
    linux.open.side_effect = range(10, 10 + len(_DISQUE) + 1)
    linux.close.side_effect = None
    linux.stat.side_effect = None
    linux.stat.return_value = SimpleNamespace(st_mode=stat.S_IFLNK)
    with pytest.raises(sysfs.TopologieInvalide):
        sysfs.AccesSysfs().lire((*_DISQUE, "diskseq"))
    assert len(linux.open.call_args_list) == len(_DISQUE) + 1
    linux.read.assert_not_called()


@pytest.mark.parametrize("valeur,acceptee", [(b"42\n", True), (b"x" * 33, False)])
def test_adaptateur_borne_la_lecture_et_ferme_les_descripteurs(linux, valeur, acceptee):
    linux.open.side_effect = iter((10, 11, 12))
    linux.close.side_effect = None
    linux.stat.side_effect = linux.fstat.side_effect = None
    linux.stat.return_value = linux.fstat.return_value = SimpleNamespace(st_mode=stat.S_IFREG)
    linux.read.side_effect = [valeur, b""]
    if acceptee:
        assert sysfs.AccesSysfs().lire(("devices", "diskseq")) == valeur
    else:
        with pytest.raises(sysfs.TopologieInvalide):
            sysfs.AccesSysfs().lire(("devices", "diskseq"))
    assert linux.read.call_args_list[0] == call(12, 33)
    assert linux.open.call_args_list[-1] == call("diskseq", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=11)
    assert linux.close.call_args_list == [call(10), call(12), call(11)]


def test_echeance_pendant_une_lecture_libere_les_descripteurs(linux):
    from labpilot.stockage.smart.stockage_smart_budget import BudgetSmart, BudgetSmartEpuise

    temps = [0]

    def lire(fd, plafond):
        temps[0] = 2
        return b"42\n"

    linux.open.side_effect = iter((10, 11, 12))
    linux.close.side_effect = None
    linux.stat.side_effect = linux.fstat.side_effect = None
    linux.stat.return_value = linux.fstat.return_value = SimpleNamespace(st_mode=stat.S_IFREG)
    linux.read.side_effect = lire
    with pytest.raises(BudgetSmartEpuise):
        sysfs.AccesSysfs(BudgetSmart(1, lambda: temps[0])).lire(("devices", "diskseq"))
    linux.read.assert_called_once_with(12, 33)
    assert linux.close.call_args_list == [call(10), call(12), call(11)]


def test_echeance_pendant_l_ouverture_du_repertoire_empêche_la_suite(linux):
    from labpilot.stockage.smart.stockage_smart_budget import BudgetSmart, BudgetSmartEpuise

    temps = [0]

    def ouvrir(*arguments, **options):
        temps[0] = 2
        return 10

    linux.open.side_effect = ouvrir
    linux.close.side_effect = None
    with pytest.raises(BudgetSmartEpuise):
        sysfs.AccesSysfs(BudgetSmart(1, lambda: temps[0])).lstat(("devices", "sda"))
    linux.open.assert_called_once_with("/sys", sysfs._DRAPEAUX_DOSSIER)
    linux.stat.assert_not_called()
    linux.close.assert_called_once_with(10)
