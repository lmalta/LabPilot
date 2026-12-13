"""Normalisation ATA et projection par le contrat, sur rapports synthétiques."""

import json
from dataclasses import asdict, replace

import pytest

from labpilot.stockage.smart.stockage_smart import EtatEligibilite
from labpilot.stockage.smart.stockage_smart_contrats import ProfilSmart
from labpilot.stockage.smart.stockage_smart_normalisation import normaliser_smart_ata
from labpilot.stockage.smart.stockage_smart_rapport import BitsSmart, CodeSmart, LectureSmart, OrigineVerdictAta, SeuilsAta, interpreter_rapport
from tests.stockage.smart.test_stockage_smart_collecte import _ATA, json_octets, rapport
from tests.stockage.smart.test_stockage_smart_contrats import bloc, construire, couverture, premier_bloc, profil_smart


_PROFIL = ProfilSmart({"ata"})
_ID = bloc()["identite"]
_MAX64 = 2**64 - 1
_MESSAGE_DERIVE = {"string": "Warning: This result is based on an Attribute check.", "severity": "warning"}
_ETATS = {"inconnu": {"etat": "inconnu", "valeur": None}, "indisponible": {"etat": "indisponible", "valeur": None}}


def normaliser(lecture, **options):
    return normaliser_smart_ata(
        lecture, **{"identite_bloc": _ID, "observation": "smart-1", "profil": _PROFIL, **options},
    )


def lecture_ata(retour=0, verdict=True, table=None, derive=False, **champs):
    doc = rapport(retour, **champs)
    if verdict is not None:
        doc["smart_status"] = {"passed": verdict}
    if table is not None:
        doc["ata_smart_attributes"] = {"table": table}
    if derive:
        doc["smartctl"]["messages"] = [_MESSAGE_DERIVE]
    return interpreter_rapport(json_octets(doc), retour, _ATA)


def attribut(etat="now", *, prepanne=False, **champs):
    """Valeurs normalisées et seuils synthétiques, sans mapping constructeur."""
    return {"id": 17, "value": 20 if etat == "now" else 45, "thresh": 20, "worst": 10 if etat else 40,
            "when_failed": etat, "flags": {"prefailure": prepanne}, **champs}


@pytest.mark.parametrize("retour,verdict,table,derive,sante,contradiction", [
    (0, True, [attribut("")], False, "sain", False),
    (0, True, None, False, None, False),
    (0, True, [], False, None, False),
    (8, False, None, False, "critique", False),
    (8 | 16, False, [attribut(prepanne=True)], True, "critique", False),
    (8 | 16, False, None, True, None, False),
    (32, True, [attribut()], False, "degrade", False),
    (32, True, [attribut()], True, "degrade", False),
    (32, True, [attribut("past")], False, "sain", False),
    (32, True, None, False, None, False),
    (64 | 128, True, [attribut("")], False, "sain", False),
    (64 | 128, None, None, False, None, False),
    (0, None, None, False, None, False),
    (0, True, None, True, None, False),
    (0, True, [attribut()], False, None, True),
    (0, True, [attribut("past")], False, None, True),
    (32, True, [attribut("")], False, None, True),
    (32, True, [attribut(prepanne=True)], True, None, True),
    (32, True, [attribut(value=54)], False, None, True),
    (8, True, None, False, None, True),
    (16, True, [attribut(prepanne=True)], False, None, True),
    (8 | 32, False, None, False, None, True),
    (8 | 16, False, [attribut("")], False, None, True),
])
def test_decisions_de_sante(retour, verdict, table, derive, sante, contradiction):
    lecture = lecture_ata(retour, verdict, table, derive, temperature={"current": 23})
    resultat = normaliser(lecture)
    assert resultat.smart["sante_smart"]["valeur"] == sante
    assert (resultat.smart["sante_smart"]["etat"] == "connu") == (sante is not None)
    assert resultat.smart["temperature_celsius"]["valeur"] == 23
    assert resultat.smart["disponibilite_smart"]["valeur"] == "accessible"
    assert (resultat.motif == CodeSmart.RETOUR_INCOHERENT) == contradiction
    if verdict is not None and lecture.verdict_rapporte is not None:
        assert resultat.origine_verdict is (OrigineVerdictAta.ATTRIBUTS if derive else OrigineVerdictAta.DIRECT)


def test_verdict_favorable_sans_preuve_d_origine_reste_inconnu():
    lecture = LectureSmart(CodeSmart.RAPPORT_PARTIEL, BitsSmart(0), True)
    resultat = normaliser(lecture)
    assert resultat.smart["sante_smart"] == _ETATS["inconnu"]
    assert resultat.smart["disponibilite_smart"] == _ETATS["inconnu"]


@pytest.mark.parametrize("table", [
    [attribut(), attribut()],
    [attribut(thresh=True)],
    [attribut(value=20.0)],
    [attribut(flags={"prefailure": 1})],
    [attribut("past", worst=50)],
    [attribut(thresh=0)],
    {"champs": "invalides"},
    [attribut(id=numero) for numero in range(1, 32)],
])
def test_preuve_de_seuil_malformee(table):
    lecture = lecture_ata(32, True, table, power_cycle_count=7)
    resultat = normaliser(lecture)
    assert resultat.motif == CodeSmart.RETOUR_INCOHERENT
    assert resultat.smart["sante_smart"] == _ETATS["inconnu"]
    assert resultat.smart["cycles_alimentation"]["valeur"] == 7


def test_seuil_zero_sans_franchissement_et_valeur_brute_ignoree():
    lecture = lecture_ata(0, True, [attribut("", value=0, thresh=0, raw={"value": 987654})])
    resultat = normaliser(lecture)
    assert resultat.smart["sante_smart"]["valeur"] == "sain"
    assert "987654" not in repr(resultat)


@pytest.mark.parametrize("code", [
    CodeSmart.OUTIL_ABSENT, CodeSmart.VERSION_INCOMPATIBLE, CodeSmart.HOTE_VIRTUALISE,
    CodeSmart.HOTE_INDETERMINE, CodeSmart.IDENTITE_INVALIDE, CodeSmart.IDENTITE_MODIFIEE,
    CodeSmart.VEILLE, CodeSmart.ENERGIE_NON_VERIFIABLE, CodeSmart.PERMISSIONS_INSUFFISANTES,
    CodeSmart.DELAI_DEPASSE, CodeSmart.BUDGET_EPUISE, CodeSmart.SORTIE_TROP_GRANDE,
    CodeSmart.PROCESSUS_RESIDUEL, CodeSmart.COLLECTE_EN_COURS, CodeSmart.STRUCTURE_INVALIDE,
    CodeSmart.IDENTITE_FINALE_INCOMPLETE,
    CodeSmart.ECHEC_COMMANDE, CodeSmart.SMART_INDISPONIBLE,
])
def test_collecte_empechee_distincte_de_la_sante_physique(code):
    resultat = normaliser(LectureSmart(code), observation=None)
    assert resultat.motif == code
    assert resultat.smart["sante_smart"] == _ETATS["indisponible"]
    assert resultat.smart["disponibilite_smart"] == _ETATS["indisponible"]


@pytest.mark.parametrize("statut", [4, 4 | 8 | 16])
def test_b_exit_checksum_sur_rapport_partiel_invalide_les_donnees(statut):
    assert ("-b", "exit") == _ATA[_ATA.index("-b"):_ATA.index("-b") + 2]
    lecture = lecture_ata(
        statut, False, [attribut(prepanne=True)], temperature={"current": 77}, power_cycle_count=200,
    )
    assert lecture.code == CodeSmart.SMART_INDISPONIBLE
    resultat = normaliser(lecture, observation=None)
    assert resultat.motif == "commande_ou_somme_controle"
    for champ in ("temperature_celsius", "cycles_alimentation", "sante_smart", "disponibilite_smart"):
        assert resultat.smart[champ] == _ETATS["indisponible"]


@pytest.mark.parametrize("options,motif,etat", [
    ({"demande": False}, "non_demande", "non_demande"),
    ({"profil": ProfilSmart({"nvme"})}, "non_demande", "non_demande"),
    ({"eligibilite": EtatEligibilite.NON_DEMANDE}, "non_demande", "non_demande"),
    ({"eligibilite": EtatEligibilite.EXCLU}, "non_eligible", "non_applicable"),
    ({"eligibilite": EtatEligibilite.INDETERMINE}, "eligibilite_indeterminee", "inconnu"),
    ({}, "observation_absente", "inconnu"),
])
def test_absences_d_observation_distinctes(options, motif, etat):
    resultat = normaliser(None, observation=None, **options)
    assert resultat.motif == motif
    assert resultat.smart["sante_smart"] == {"etat": etat, "valeur": None}


@pytest.mark.parametrize("champ,valeur,acceptee", [
    ("temperature_celsius", -273, True), ("temperature_celsius", -274, False),
    ("temperature_celsius", 1001, False), ("temperature_celsius", False, False),
    ("heures_fonctionnement", _MAX64, True), ("heures_fonctionnement", _MAX64 + 1, False),
    ("cycles_alimentation", -1, False), ("cycles_alimentation", 1.0, False),
    ("cycles_alimentation", 0, True),
])
def test_valeurs_absentes_ou_invalides_restant_inconnues(champ, valeur, acceptee):
    lecture = LectureSmart(CodeSmart.RAPPORT_PARTIEL, BitsSmart(0))
    groupe = normaliser(replace(lecture, **{champ: valeur})).smart
    assert groupe[champ]["etat"] == ("connu" if acceptee else "inconnu")
    assert groupe[champ]["valeur"] == (valeur if acceptee else None)
    assert groupe["disponibilite_smart"]["valeur"] == ("accessible" if acceptee else None)


def test_provenance_exacte_et_serialisation_par_le_contrat():
    brut = bloc()
    lecture = lecture_ata(
        table=[attribut("")], temperature={"current": -17}, power_on_time={"hours": _MAX64}, power_cycle_count=0,
    )
    resultat = normaliser(lecture, identite_bloc=brut["identite"])
    brut["smart"] = resultat.smart
    assert resultat.smart["heures_fonctionnement"]["valeur"] == _MAX64
    sortie = premier_bloc(construire([brut], couverture(), profil=profil_smart(("ata",))))
    assert sortie["smart"]["heures_fonctionnement"]["valeur"] == str(_MAX64)
    assert sortie["smart"]["cycles_alimentation"]["valeur"] == "0"
    assert sortie["smart"]["temperature_celsius"]["valeur"] == -17
    for champ in ("temperature_celsius", "heures_fonctionnement", "cycles_alimentation", "sante_smart", "disponibilite_smart"):
        assert sortie["smart"][champ]["provenance"] == {
            "source": "linux_local", "equipement": "hote_labpilot", "methode": "smartctl_ata",
            "observation": "smart-1", "perimetre_mesure": {
                "ressource": brut["identite"], "portee": "smart_physique", "nature": "physique",
            },
        }
    autre = bloc(16)
    autre["smart"] = resultat.smart
    with pytest.raises(ValueError, match="Périmètre de mesure SMART incohérent"):
        construire([autre], couverture(), profil=profil_smart(("ata",)))


@pytest.mark.parametrize("options,message", [
    ({"observation": None}, "exige une observation"),
    ({"observation": "MARQUEUR_PRIVE"}, "Identifiant d’observation"),
    ({"identite_bloc": {**_ID, "identifiant_natif": "/dev/sda"}}, "Identité de bloc"),
    ({"identite_bloc": {**_ID, "type_ressource": "partition"}}, "Identité de bloc"),
    ({"identite_bloc": {**_ID, "source": "externe"}}, "Identité de bloc"),
    ({"identite_bloc": {**_ID, "wwn": "MARQUEUR_PRIVE"}}, "Identité de bloc"),
])
def test_provenance_non_representable_refusee_sans_echo(options, message):
    with pytest.raises(ValueError, match=message) as erreur:
        normaliser(lecture_ata(table=[attribut("")]), **options)
    assert "MARQUEUR_PRIVE" not in str(erreur.value) and "/dev/" not in str(erreur.value)


def test_attributs_constructeurs_non_projetes_meme_avec_autorisation_statique():
    prive = "MARQUEUR_PRIVE"
    lecture = lecture_ata(
        table=[attribut("", id=5, raw={"value": 999999, "string": prive}, name=prive)],
        serial_number=prive, wwn=prive, diskseq=prive,
        endurance_used={"current_percent": 20}, spare_available={"current_percent": 95},
    )
    autorisations = {"ata": {"secteurs_realloues", "usure_ssd_pourcent", "reserve_disponible_pourcent"}}
    for profil in (_PROFIL, ProfilSmart({"ata"}, autorisations)):
        resultat = normaliser(lecture, profil=profil)
        for champ in ("secteurs_realloues", "secteurs_en_attente", "secteurs_non_corrigibles",
                      "usure_ssd_pourcent", "reserve_disponible_pourcent", "erreurs_integrite"):
            assert resultat.smart[champ] == _ETATS["inconnu"]
        texte = json.dumps(asdict(resultat))
        assert all(marqueur not in texte for marqueur in (prive, "/dev/", "999999", "raw", "diskseq", "wwn"))


def test_retrocompatibilite_de_la_projection_historique():
    brut = bloc()
    historique = construire([brut])
    normaliser(lecture_ata(), identite_bloc=brut["identite"])
    assert json.dumps(construire([brut])) == json.dumps(historique)
    assert "smart" not in premier_bloc(historique)


def attribut_sans_pire(etat=""):
    ligne = attribut(etat)
    del ligne["worst"]
    return ligne


@pytest.mark.parametrize("table,preuves", [
    (None, {SeuilsAta.INDETERMINES}),
    ([], {SeuilsAta.INDETERMINES}),
    ([attribut("")], {SeuilsAta.AUCUN_FRANCHISSEMENT}),
    ([attribut(""), {"id": 18}], {SeuilsAta.AUCUN_FRANCHISSEMENT, SeuilsAta.INDETERMINES}),
    ([attribut("past"), {"id": 18}], {SeuilsAta.HISTORIQUE_SEUL, SeuilsAta.INDETERMINES}),
    ([attribut(), {"id": 18}], {SeuilsAta.FRANCHISSEMENT_ACTUEL, SeuilsAta.INDETERMINES}),
    ([attribut(prepanne=True), {"id": 18}], {SeuilsAta.PREPANNE_ACTUELLE, SeuilsAta.INDETERMINES}),
    ([attribut(value=54), attribut("", id=18)], {SeuilsAta.INCOHERENTS, SeuilsAta.AUCUN_FRANCHISSEMENT}),
    ([attribut_sans_pire()], {SeuilsAta.INDETERMINES}),
    ([attribut_sans_pire("past")], {SeuilsAta.INDETERMINES}),
    ([attribut("", worst=True)], {SeuilsAta.INDETERMINES}),
    ([attribut("past", worst=30)], {SeuilsAta.INCOHERENTS}),
    ([attribut("", worst=10)], {SeuilsAta.INCOHERENTS}),
    ([attribut(), attribut("")], {SeuilsAta.INCOHERENTS}),
])
def test_preuves_de_seuils_et_completude_independantes_de_l_ordre(table, preuves):
    initial = lecture_ata(table=table).seuils
    inverse = lecture_ata(table=None if table is None else list(reversed(table))).seuils
    assert initial == inverse
    assert set(initial) == preuves


@pytest.mark.parametrize("messages,origine", [
    ([], OrigineVerdictAta.DIRECT),
    ([{"severity": "warning", "string": "Autre indication"}], OrigineVerdictAta.DIRECT),
    ([_MESSAGE_DERIVE], OrigineVerdictAta.ATTRIBUTS),
    (None, OrigineVerdictAta.INDETERMINEE),
    ({}, OrigineVerdictAta.INDETERMINEE),
    ([{}], OrigineVerdictAta.INDETERMINEE),
    ([{"severity": "warning", "string": "x" * 513}], OrigineVerdictAta.INDETERMINEE),
    ([{**_MESSAGE_DERIVE, "severity": "information"}], OrigineVerdictAta.INDETERMINEE),
    ([_MESSAGE_DERIVE, {}], OrigineVerdictAta.INDETERMINEE),
])
def test_enveloppe_messages_verdict_et_independance_des_mesures(messages, origine):
    doc = rapport(
        smart_status={"passed": True}, temperature={"current": 23},
        ata_smart_attributes={"table": [attribut("")]},
    )
    doc["smartctl"]["messages"] = messages
    lecture = interpreter_rapport(json_octets(doc), 0, _ATA)
    assert lecture.origine_verdict is origine
    sortie = normaliser(lecture)
    assert sortie.smart["sante_smart"]["valeur"] == ("sain" if origine is OrigineVerdictAta.DIRECT else None)
    assert sortie.smart["temperature_celsius"]["valeur"] == 23
    assert "Attribute check" not in repr(sortie)


@pytest.mark.parametrize("retour,verdict,table,derive,sante,contradiction", [
    (32, True, [attribut("past"), {"id": 18}], False, None, False),
    (0, True, [attribut(""), {"id": 18}], False, None, False),
    (32, True, [attribut(), {"id": 18}], True, "degrade", False),
    (32, True, [attribut(prepanne=True), {"id": 18}], False, "degrade", False),
    (8 | 16, False, [attribut(prepanne=True), {"id": 18}], True, "critique", False),
    (8 | 16, False, [attribut(""), {"id": 18}], False, "critique", False),
    (8, False, [attribut(prepanne=True)], False, None, True),
    (8, False, [attribut("past")], False, "critique", False),
    (8, False, [attribut(prepanne=True)], True, None, True),
    (8 | 32, None, None, False, None, True),
    (8 | 16, None, None, False, None, False),
    (16, None, None, False, None, True),
])
def test_masque_documente_et_preuves_partielles(retour, verdict, table, derive, sante, contradiction):
    lecture = lecture_ata(retour, verdict, table, derive, temperature={"current": 23})
    resultat = normaliser(lecture)
    assert resultat.smart["sante_smart"]["valeur"] == sante
    assert (resultat.motif == CodeSmart.RETOUR_INCOHERENT) == contradiction
    assert resultat.smart["temperature_celsius"]["valeur"] == 23
