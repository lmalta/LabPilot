import json
import traceback
from unittest.mock import Mock

import pytest

from labpilot.reseau import audit_mac_proxmox as module
from labpilot.reseau.audit_mac_collecte import _Collecte
from labpilot.agent.tools import OUTILS


_MAC = "02:00:5e:00:53:01"
_MARQUEUR = "configuration-brute-fictive-a-exclure"


def couverture(recenses, **comptes):
    return {
        "recenses": recenses, "cibles_non_resolues": 0, "completes": 0, "partielles": 0,
        "indisponibles": 0, "non_tentees": 0, "interrompues": 0, **comptes,
    }


def occurrence(vmid=101, **champs):
    return {
        "mac": _MAC, "vmid": vmid, "type": "qemu", "interface": "net0", "noeud": "pve-exemple",
        "qualite": "validee", "etat": "actif", **champs,
    }


def executer(monkeypatch, compteurs, occurrences=None, diagnostics=None, etat="fin_normale"):
    collecter = Mock(return_value=_Collecte(compteurs, occurrences or [], diagnostics or [], etat))
    monkeypatch.setattr(module, "_collecter_configurations_mac", collecter)
    resultat = module.audit_mac_proxmox()
    collecter.assert_called_once_with()
    return resultat


@pytest.mark.parametrize(("compteurs", "occurrences", "diag", "etat", "statut", "constat"), [
    (couverture(0), [], [], "fin_normale", "complete", "aucun_doublon_detecte"),
    (couverture(None), [], [{"source": "inventaire", "code": "tls"}],
     "erreur_enfant", "indisponible", "indeterminable"),
    (couverture(1, completes=1), [occurrence()], [],
     "fin_normale", "complete", "aucun_doublon_detecte"),
    (couverture(5, completes=1, non_tentees=1, interrompues=1, cibles_non_resolues=1, indisponibles=1),
     [occurrence()], [{"source": "audit", "code": "budget_temps_atteint"}],
     "interruption_superviseur", "partielle", "aucun_doublon_detecte"),
])
def test_couverture_et_absence_de_doublon(monkeypatch, compteurs, occurrences, diag, etat, statut, constat):
    resultat = executer(monkeypatch, compteurs, occurrences, diag, etat)
    assert resultat == {
        "statut": statut, "couverture": compteurs, "constat": constat, "groupes": [],
        "perimetre": {"visibilite": "invites_visibles_par_acl", "configuration": "courante"},
        "nombre_paires": 0, "evaluations_tronquees": False, "diagnostics": diag,
    }


def test_categories_cumulatives_et_scenarios(monkeypatch):
    resultat = executer(monkeypatch, couverture(3, completes=3), [
        occurrence(103, type="lxc", noeud="pve-autre-exemple"),
        occurrence(101, interface="net1"),
        occurrence(102, etat="arrete"),
        occurrence(101, mac=_MAC.upper()),
    ])
    groupe, = resultat["groupes"]
    assert groupe["constat"] == "doublon_declare"
    assert groupe["mac"] == _MAC
    assert groupe["categories"] == ["meme_invite", "meme_noeud", "inter_noeuds", "mixte_qemu_lxc"]
    assert len(groupe["membres"]) == 4
    assert {e["scenario"] for e in groupe["evaluations"]} == {"actif_arrete", "deux_actifs"}
    assert {e["risque"] for e in groupe["evaluations"]} == {"indetermine"}


@pytest.mark.parametrize(("avec_deux_validees", "constat"), [
    (True, "doublon_declare"), (False, "indice_a_confirmer"),
])
def test_collecte_partielle_conserve_les_indices(monkeypatch, avec_deux_validees, constat):
    occurrences = [occurrence(101), occurrence(102, qualite="indice_ligne_rejetee")]
    if avec_deux_validees:
        occurrences.append(occurrence(103))
    completes = 1 + int(avec_deux_validees)
    resultat = executer(monkeypatch, couverture(completes + 1, completes=completes, partielles=1), occurrences)
    groupe, = resultat["groupes"]
    assert resultat["statut"] == "partielle"
    assert groupe["constat"] == constat
    assert len(groupe["membres"]) == len(occurrences)


@pytest.mark.parametrize(("etat", "compteurs", "statut"), [
    ("interruption_superviseur", couverture(3, completes=2, interrompues=1), "partielle"),
    ("erreur_enfant", couverture(2, completes=2), "complete"),
])
def test_arret_anormal_conserve_les_preuves_et_le_diagnostic(monkeypatch, etat, compteurs, statut):
    diagnostic = {"source": "audit", "code": "collecte_interrompue"}
    resultat = executer(monkeypatch, compteurs, [occurrence(101), occurrence(102)], [diagnostic], etat)
    assert resultat["couverture"] == compteurs
    assert resultat["statut"] == statut
    assert resultat["constat"] == "doublons_declares_detectes"
    assert resultat["diagnostics"] == [diagnostic]
    assert resultat["nombre_paires"] == 1


def test_plafond_determinisme_et_selection_des_champs(monkeypatch):
    occurrences = [occurrence(vmid, commentaire=_MARQUEUR) for vmid in range(101, 122)]
    compteurs = couverture(21, completes=21)
    resultat = executer(monkeypatch, compteurs, occurrences)
    assert resultat == executer(monkeypatch, compteurs, list(reversed(occurrences)))
    assert resultat["statut"] == "complete"
    assert resultat["nombre_paires"] == 210
    assert resultat["evaluations_tronquees"]
    groupe, = resultat["groupes"]
    assert len(groupe["evaluations"]) == 200 and len(groupe["membres"]) == 21
    assert _MARQUEUR not in json.dumps(resultat, allow_nan=False)


@pytest.mark.parametrize("collecte", [
    _Collecte(couverture(1), [], [], "fin_normale"),
    _Collecte(couverture(0), [], [], "erreur_enfant"),
    _Collecte(couverture(0), [], [], _MARQUEUR),
    _Collecte(couverture(1, completes=1), [occurrence(interface=_MARQUEUR)], [], "fin_normale"),
])
def test_violation_interne_signalee_sans_fuite(monkeypatch, collecte):
    monkeypatch.setattr(module, "_collecter_configurations_mac", Mock(return_value=collecte))
    with pytest.raises(RuntimeError, match="résultat interne.*invalide") as erreur:
        module.audit_mac_proxmox()
    assert _MARQUEUR not in str(erreur.value)
    assert erreur.value.__context__ is erreur.value.__cause__ is None
    assert _MARQUEUR not in "".join(traceback.format_exception(erreur.value))


def test_exception_du_collecteur_assainie(monkeypatch):
    monkeypatch.setattr(module, "_collecter_configurations_mac", Mock(side_effect=RuntimeError(_MARQUEUR)))
    with pytest.raises(RuntimeError, match="collecte interne.*échoué") as erreur:
        module.audit_mac_proxmox()
    assert _MARQUEUR not in str(erreur.value)
    assert erreur.value.__context__ is erreur.value.__cause__ is None
    assert _MARQUEUR not in "".join(traceback.format_exception(erreur.value))


@pytest.mark.parametrize(("echec_collecteur", "message_public"), [
    (True, "La collecte interne des adresses MAC Proxmox a échoué."),
    (False, "Le résultat interne de l’audit des adresses MAC Proxmox est invalide."),
])
def test_erreur_assainie_pendant_le_traitement_d_une_exception_appelante(
    monkeypatch, echec_collecteur, message_public,
):
    if echec_collecteur:
        collecter = Mock(side_effect=RuntimeError(_MARQUEUR))
    else:
        collecter = Mock(return_value=_Collecte(
            couverture(1, completes=1), [occurrence(interface=_MARQUEUR)], [], "fin_normale",
        ))
    monkeypatch.setattr(module, "_collecter_configurations_mac", collecter)
    marqueur_appelant = "exception-appelante-fictive"
    try:
        try:
            raise LookupError(marqueur_appelant)
        except LookupError as cause:
            raise ValueError(marqueur_appelant) from cause
    except ValueError as initiale:
        attributs_initiaux = (
            initiale.args, initiale.__traceback__, initiale.__context__,
            initiale.__cause__, initiale.__suppress_context__,
        )
        with pytest.raises(RuntimeError) as capture:
            module.audit_mac_proxmox()
        publique = capture.value
        assert str(publique) == message_public
        assert publique.__context__ is None
        assert publique.__cause__ is None
        trace = "".join(traceback.format_exception(publique))
        assert _MARQUEUR not in trace
        assert marqueur_appelant not in trace
        assert (
            initiale.args, initiale.__traceback__, initiale.__context__,
            initiale.__cause__, initiale.__suppress_context__,
        ) == attributs_initiaux


def test_point_entree_sans_argument_et_enregistre_dans_le_catalogue_python(monkeypatch):
    collecter = Mock()
    monkeypatch.setattr(module, "_collecter_configurations_mac", collecter)
    with pytest.raises(TypeError):
        module.audit_mac_proxmox(vmid=101)
    collecter.assert_not_called()
    assert "audit_mac_proxmox" in OUTILS
