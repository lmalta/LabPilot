import json
from copy import deepcopy
from dataclasses import replace

import pytest

from labpilot.stockage.stockage_contrats import (
    CAPACITE_MAX,
    ETATS_INFORMATION,
    FormatIdentifiant,
    ProfilCollecte,
    ProfilRessource,
    RegleChamp,
    RegleDiagnostic,
    RegleRelation,
    RegleSection,
    RegleTaux,
    construire_resultat_stockage,
)


TOTAL = "capacite_totale_octets"
UTILISEE = "capacite_utilisee_octets"
PROVISIONNEE = "capacite_provisionnee_octets"
PHYSIQUE = "capacite_physique_octets"
DISPONIBLE = "capacite_disponible_octets"
REEL = "utilisation_reelle"
PROVISION = "provisionnement_logique"
MESURES_ESPACE = ("espace_reference_octets", "espace_logique_utilise_octets")
MESURE = "mesure"
CALCUL = "calcul"
IDENTIFIANT = FormatIdentifiant(r"[A-Za-z0-9_.-]+", 1, 24)
METHODES = frozenset({MESURE, CALCUL})
PORTEES = frozenset({"cible", "volume", "pool"})
REGLE_OPTIONNELLE = RegleChamp(False, ETATS_INFORMATION, METHODES, PORTEES)
REGLE_ATTENDUE = replace(REGLE_OPTIONNELLE, attendu=True)
PERIMETRE = {
    "source": "linux_local", "equipement": "exemple", "portee": "cible",
    "visibilite": "cible", "visibilite_demandee": "cible",
}
DEMANDE = {"volumes": frozenset()}


def identite(nom="001", source="linux_local"):
    return {"source": source, "equipement": "exemple", "type_ressource": "volume", "identifiant_natif": nom}


def portee(nom="001", nature="logique", code="volume"):
    return {"ressource": identite(nom), "portee": code, "nature": nature}


def provenance(methode=MESURE, **details):
    return {"source": "linux_local", "equipement": "exemple", "methode": methode, **details}


def qualifie(etat, valeur=None, origine=None):
    return {"etat": etat, "valeur": valeur, **({"provenance": origine} if origine is not None else {})}


def capacite(valeur, perimetre=None, observation="instantane-1"):
    return qualifie("connu", valeur, provenance(perimetre_mesure=perimetre or portee(), observation=observation))


def taux(champ=UTILISEE, denominateur=TOTAL, numerateur=None, reference=None):
    reference = reference or portee()
    return qualifie("connu", origine=provenance(CALCUL, perimetre_mesure=reference, operandes={
        "numerateur": {"champ": champ, "perimetre_mesure": numerateur or portee()},
        "denominateur": {"champ": denominateur, "perimetre_mesure": reference},
    }))


def lien(etat, cible=None, **details):
    return {"type": "adosse_a", "etat": etat, "cible": cible or identite("002"), "provenance": provenance(**details)}


def volume(nom="001", utilisee=1, total=4):
    return {
        "identite": identite(nom),
        "capacites": {
            UTILISEE: capacite(utilisee, portee(nom)), TOTAL: capacite(total, portee(nom)),
            DISPONIBLE: qualifie("non_demande"), PHYSIQUE: qualifie("non_demande"),
            PROVISIONNEE: qualifie("non_demande"),
        },
        "occupation": {REEL: qualifie("non_demande"), PROVISION: qualifie("non_demande")},
        "sante": qualifie("non_demande"), "disponibilite": qualifie("non_demande"),
        "etat_administratif": qualifie("non_demande"), "etat_natif": qualifie("non_demande"),
        "relations": qualifie("non_demande"),
    }


def section(ressources=None, etat="connu", nombre=0, couverture="complete"):
    return {"etat": etat, "ressources": ressources, "nombre_rejets": nombre, "couverture": couverture}


@pytest.fixture
def profil():
    champs = dict.fromkeys((
        PROVISIONNEE, PHYSIQUE, DISPONIBLE, REEL, PROVISION, "sante", "disponibilite",
        "etat_administratif", "etat_natif", "relations",
    ), REGLE_OPTIONNELLE)
    champs.update({UTILISEE: REGLE_ATTENDUE, TOTAL: REGLE_ATTENDUE})
    logique = (MESURE, "volume", "logique")
    physique = (MESURE, "pool", "physique")
    type_ = ProfilRessource(
        IDENTIFIANT, champs, frozenset({"UNKNOWN", "ONLINE"}),
        {"adosse_a": RegleRelation(
            {etat: frozenset({MESURE}) for etat in ("declaree", "confirmee", "non_resolue")},
            {MESURE: frozenset({"reference_stable"})}, True,
        )},
        {
            REEL: (RegleTaux(CALCUL, TOTAL, logique, logique),),
            PROVISION: (RegleTaux(CALCUL, PHYSIQUE, logique, physique, "adosse_a"),),
        },
    )
    regle = RegleSection(frozenset({"volume"}), METHODES)
    return ProfilCollecte(
        "linux_local", {"volumes": regle, "pools": replace(regle, non_applicable=lambda p, faits: p["portee"] == "volume")},
        {"volume": type_}, METHODES, PORTEES, IDENTIFIANT, IDENTIFIANT, IDENTIFIANT,
        {"delai_depasse": RegleDiagnostic("erreur", True), "inventaire": RegleDiagnostic("information", False)},
        {"truenas": (IDENTIFIANT, {"volume": IDENTIFIANT})},
    )


def collecte(profil, volumes=None, *, sections=None, demande=None, perimetre=None, diagnostics=None):
    donnees = {
        "volumes": section([volume()] if volumes is None else volumes),
        "pools": section(etat="non_demande", couverture=None),
    }
    donnees.update(sections or {})
    return construire_resultat_stockage(
        profil, {**PERIMETRE, **(perimetre or {})}, DEMANDE if demande is None else demande,
        donnees, diagnostics or [],
    )


def volumes_du(resultat):
    return resultat["sections"]["volumes"]["ressources"]


@pytest.mark.parametrize("valeur", [0, 2**53 - 1, 2**53, 2**53 + 1, 2**64, CAPACITE_MAX])
def test_exactitude_json(profil, valeur):
    brut = volume(utilisee=valeur, total=0)
    copie = deepcopy(brut)
    resultat = collecte(profil, [brut])
    assert brut == copie
    valeur_json = volumes_du(json.loads(json.dumps(resultat, allow_nan=False)))[0]["capacites"][UTILISEE]["valeur"]
    assert type(valeur_json) is str and valeur_json == str(valeur)
    assert resultat["statut"] == "complete"


@pytest.mark.parametrize("valeur", [-1, 2**128, True, False, 1.0, float("nan"), float("inf"), "123", None])
def test_capacites_invalides(profil, valeur):
    with pytest.raises(ValueError, match="hors limites"):
        collecte(profil, [volume(utilisee=valeur)])


@pytest.mark.parametrize("etat,statut", [("inconnu", "partielle"), ("indisponible", "partielle")])
def test_champ_attendu_non_renseigne(profil, etat, statut):
    brut = volume()
    brut["capacites"][TOTAL] = qualifie(etat)
    resultat = collecte(profil, [brut])
    assert resultat["statut"] == statut
    assert volumes_du(resultat)[0]["capacites"][TOTAL] == qualifie(etat)
    assert bool(resultat["diagnostics"]) == (etat == "indisponible")


@pytest.mark.parametrize("etat", ["non_applicable", "non_demande"])
def test_etats_exclus_interdits_sur_un_champ_attendu(profil, etat):
    brut = volume()
    brut["capacites"][TOTAL] = qualifie(etat)
    with pytest.raises(ValueError):
        collecte(profil, [brut])


def test_champ_attendu_legitimement_non_applicable(profil):
    type_ = profil.types["volume"]
    regle = replace(REGLE_ATTENDUE, non_applicable=lambda identite, faits: identite["identifiant_natif"] == "sans-total")
    type_ = replace(type_, champs={**type_.champs, TOTAL: regle})
    brut = volume("sans-total")
    profil = replace(profil, types={"volume": type_})
    with pytest.raises(ValueError, match="Applicabilité"):
        collecte(profil, [brut])
    brut["capacites"][TOTAL] = qualifie("non_applicable")
    assert collecte(profil, [brut])["statut"] == "complete"


def test_etats_section_et_demande(profil):
    with pytest.raises(ValueError, match="Aucune section"):
        collecte(profil, demande={})
    exclue = section(etat="non_demande", couverture=None)
    inapplicable = section(etat="non_applicable", couverture=None)
    sections = {"volumes": exclue, "pools": inapplicable}
    with pytest.raises(ValueError, match="Applicabilité"):
        collecte(profil, sections=sections, demande={"pools": frozenset()})
    resultat = collecte(profil, sections=sections, demande={"pools": frozenset()}, perimetre={"portee": "volume"})
    assert resultat["statut"] == "complete"
    with pytest.raises(ValueError, match="demande"):
        collecte(profil, sections={"volumes": exclue})
    with pytest.raises(ValueError, match="demande"):
        collecte(profil, sections={"pools": section([])})


def test_statuts_avec_sections_connues_vides_et_en_echec(profil):
    assert collecte(profil, [])["statut"] == "complete"
    echec = section(etat="indisponible", couverture="inconnue")
    diagnostic = {"section": "volumes", "code": "delai_depasse"}
    resultat = collecte(profil, sections={"volumes": echec}, diagnostics=[diagnostic])
    assert resultat["statut"] == "indisponible"
    assert resultat["diagnostics"][-1] == {**diagnostic, "niveau": "erreur"}
    resultat = collecte(profil, sections={"volumes": echec, "pools": section([])},
                        demande={"volumes": frozenset(), "pools": frozenset()}, diagnostics=[diagnostic])
    assert resultat["statut"] == "partielle"
    with pytest.raises(ValueError, match="indisponibilité"):
        collecte(profil, sections={"volumes": echec})
    inconnu = section(etat="inconnu", couverture="inconnue")
    assert collecte(profil, sections={"volumes": inconnu})["statut"] == "indisponible"


def test_couverture_par_compte(profil):
    visibilite = {"visibilite": "visible_par_compte"}
    assert collecte(profil, [], perimetre={**visibilite, "visibilite_demandee": "visible_par_compte"})["statut"] == "complete"
    with pytest.raises(ValueError, match="visibilité"):
        collecte(profil, perimetre=visibilite)
    sections = {"volumes": section([volume()], couverture="limitee")}
    with pytest.raises(ValueError, match="couverture manquant"):
        collecte(profil, sections=sections, perimetre=visibilite)
    diagnostic = {"section": "volumes", "code": "couverture_limitee"}
    resultat = collecte(profil, sections=sections, perimetre=visibilite, diagnostics=[diagnostic])
    assert resultat["statut"] == "partielle"
    assert resultat["diagnostics"] == [{**diagnostic, "niveau": "limitation"}]


def test_couverture_inconnue_et_information(profil):
    sections = {"volumes": section([volume()], couverture="inconnue")}
    assert collecte(profil, sections=sections)["statut"] == "partielle"
    profil = replace(profil, sections={**profil.sections, "volumes": replace(
        profil.sections["volumes"], couverture_attendue=False,
    )})
    resultat = collecte(profil, sections=sections, diagnostics=[{"section": "volumes", "code": "inventaire"}])
    assert resultat["statut"] == "complete"
    assert {d["niveau"] for d in resultat["diagnostics"]} == {"information"}
    with pytest.raises(ValueError, match="liste vide"):
        collecte(profil, sections={"volumes": section([], couverture="inconnue")})


def test_rejets_different_d_une_liste_vide(profil):
    diagnostic = {"section": "volumes", "code": "lignes_rejetees", "nombre": 2}
    resultat = collecte(profil, sections={"volumes": section([], nombre=2)}, diagnostics=[diagnostic])
    assert resultat["statut"] == "indisponible"
    assert resultat["sections"]["volumes"]["etat"] == "indisponible"
    assert volumes_du(resultat) is None
    resultat = collecte(profil, sections={"volumes": section([volume()], nombre=2)}, diagnostics=[diagnostic])
    assert resultat["statut"] == "partielle" and len(volumes_du(resultat)) == 1
    assert resultat["diagnostics"] == [{**diagnostic, "niveau": "limitation"}]


@pytest.mark.parametrize("nombre, diagnostics", [(1, []), (1, [2]), (1, [1, 1]), (0, [1]), (1, [True]), (-1, []), (2**53, [])])
def test_compteurs_et_diagnostics_invalides(profil, nombre, diagnostics):
    with pytest.raises(ValueError):
        collecte(profil, sections={"volumes": section([volume()], nombre=nombre)}, diagnostics=[
            {"section": "volumes", "code": "lignes_rejetees", "nombre": compte} for compte in diagnostics
        ])


def test_relations_et_identites_qualifiees(profil):
    brut = volume()
    liens = [
        lien("non_resolue", {"reference_native": "pool-inconnu", "source": "truenas"}),
        lien("declaree", identite("001", "truenas")),
        lien("confirmee", identite("0010"), preuve="reference_stable"),
    ]
    brut["relations"] = qualifie("connu", liens, provenance())
    demande = {"volumes": frozenset({"relations"})}
    resultat = collecte(profil, [brut], demande=demande)
    sortie = volumes_du(resultat)[0]
    assert sortie["identite"]["identifiant_natif"] == "001"
    assert {item["etat"] for item in sortie["relations"]["valeur"]} == {"confirmee", "declaree", "non_resolue"}
    assert sortie["relations"]["valeur"][1]["cible"] == identite("001", "truenas")
    assert resultat["diagnostics"][0]["code"] == "relation_non_resolue"
    assert resultat["statut"] == "partielle"


@pytest.mark.parametrize("liens", [
    [lien("confirmee")], [lien("confirmee", preuve="preuve_inconnue")],
    [lien("declaree", {"reference_native": "pool"})], [lien("non_resolue", identite())],
    [lien("non_resolue", {"reference_native": ""})], [lien("non_resolue", {"reference_native": "abc\n"})],
    [lien("confirmee", preuve="reference_stable"), lien("declaree")],
])
def test_relations_invalides(profil, liens):
    brut = volume()
    brut["relations"] = qualifie("connu", liens, provenance())
    with pytest.raises(ValueError):
        collecte(profil, [brut], demande={"volumes": frozenset({"relations"})})


def test_identites_dupliquees_ou_hors_perimetre(profil):
    with pytest.raises(ValueError, match="dupliquée"):
        collecte(profil, [volume(), volume()])
    with pytest.raises(ValueError, match="dupliquée"):
        collecte(profil, sections={"pools": section([volume()])},
                 demande={"volumes": frozenset(), "pools": frozenset()})
    brut = volume()
    brut["identite"]["source"] = "truenas"
    with pytest.raises(ValueError, match="hors du périmètre"):
        collecte(profil, [brut])


@pytest.mark.parametrize("utilisee,total,valeur,code", [
    (0, 7, 0, None), (1, 32, 313, None), (1, 6, 1667, None), (2, 3, 6667, None),
    (CAPACITE_MAX, CAPACITE_MAX, 10000, None),
    (1000001, 1000000, None, "taux_incompatible"), (1, 0, None, "taux_indetermine"),
])
def test_utilisation_calculee_et_sante_independante(profil, utilisee, total, valeur, code):
    brut = volume(utilisee=utilisee, total=total)
    brut["occupation"][REEL] = taux()
    brut.update({
        "sante": qualifie("inconnu"), "etat_natif": qualifie("connu", "UNKNOWN", provenance()),
        "disponibilite": qualifie("connu", "accessible", provenance()),
        "etat_administratif": qualifie("connu", "maintenance", provenance()),
    })
    selection = frozenset({REEL, "sante", "etat_natif", "disponibilite", "etat_administratif"})
    resultat = collecte(profil, [brut], demande={"volumes": selection})
    sortie = volumes_du(resultat)[0]
    assert sortie["capacites"][UTILISEE]["valeur"] == str(utilisee)
    assert sortie["capacites"][TOTAL]["valeur"] == str(total)
    assert sortie["sante"] == qualifie("inconnu")
    assert sortie["etat_natif"]["valeur"] == "UNKNOWN"
    assert sortie["disponibilite"]["valeur"] == "accessible"
    assert sortie["etat_administratif"]["valeur"] == "maintenance"
    info = sortie["occupation"][REEL]
    if code:
        assert info == qualifie("inconnu")
        assert [d["code"] for d in resultat["diagnostics"]] == [code]
    else:
        assert info["etat"] == "connu" and info["valeur"] == valeur
        assert info["provenance"]["operandes"] == brut["occupation"][REEL]["provenance"]["operandes"]


@pytest.mark.parametrize("modification,code", [
    ("observe_autre", "taux_incompatible"), ("sans_observation", "taux_incompatible"),
    ("methode", "taux_incompatible"), ("nature", "taux_incompatible"),
    ("portee", "taux_incompatible"), ("operande_absent", "taux_indetermine"),
    ("reference_fausse", "taux_incompatible"), ("denominateur_arbitraire", "taux_incompatible"),
])
def test_operandes_referencees_et_compatibles(profil, modification, code):
    brut = volume()
    info_total = brut["capacites"][TOTAL]
    brut["occupation"][REEL] = taux()
    origine_total = info_total["provenance"]
    if modification == "observe_autre":
        origine_total["observation"] = "instantane-2"
    elif modification == "sans_observation":
        del origine_total["observation"]
    elif modification == "methode":
        origine_total["methode"] = CALCUL
    elif modification == "nature":
        origine_total["perimetre_mesure"]["nature"] = "physique"
    elif modification == "portee":
        origine_total["perimetre_mesure"]["portee"] = "pool"
    elif modification == "operande_absent":
        brut["capacites"][TOTAL] = qualifie("inconnu")
    elif modification == "reference_fausse":
        brut["occupation"][REEL]["provenance"]["operandes"]["numerateur"]["perimetre_mesure"] = portee("introuvable")
    else:
        brut["occupation"][REEL]["provenance"]["operandes"]["denominateur"]["champ"] = UTILISEE
    resultat = collecte(profil, [brut], demande={"volumes": frozenset({REEL})})
    assert volumes_du(resultat)[0]["occupation"][REEL] == qualifie("inconnu")
    assert [d["code"] for d in resultat["diagnostics"]] == [code]


@pytest.mark.parametrize("provisionnee,relation,attendu,diagnostic", [
    (15, "confirmee", 15000, None), (15, "declaree", None, "taux_incompatible"),
    (CAPACITE_MAX, "confirmee", None, "taux_hors_limites"),
])
def test_provisionnement_sur_une_reference_distincte(profil, provisionnee, relation, attendu, diagnostic):
    brut = volume()
    pool = volume("002")
    perimetre = portee("002", "physique", "pool")
    pool["capacites"][PHYSIQUE] = capacite(10, perimetre)
    pool["capacites"][PROVISIONNEE] = qualifie("inconnu")
    pool["relations"] = qualifie("connu", [], provenance())
    pool["occupation"][PROVISION] = qualifie("inconnu")
    brut["capacites"][PROVISIONNEE] = capacite(provisionnee)
    brut["capacites"][PHYSIQUE] = qualifie("inconnu")
    details = {"preuve": "reference_stable"} if relation == "confirmee" else {}
    brut["relations"] = qualifie("connu", [lien(relation, **details)], provenance())
    brut["occupation"][PROVISION] = taux(PROVISIONNEE, PHYSIQUE, reference=perimetre)
    resultat = collecte(profil, [pool, brut], demande={"volumes": frozenset({PHYSIQUE, PROVISIONNEE, PROVISION, "relations"})})
    assert volumes_du(resultat)[0]["occupation"][PROVISION]["valeur"] == attendu
    assert [d["code"] for d in resultat["diagnostics"]] == ([diagnostic] if diagnostic else [])


def test_un_taux_optionnel_et_un_taux_attendu(profil):
    brut = volume(total=0)
    brut["occupation"][REEL] = taux()
    assert collecte(profil, [brut], demande={"volumes": frozenset({REEL})})["statut"] == "complete"
    type_ = profil.types["volume"]
    type_ = replace(type_, champs={**type_.champs, REEL: REGLE_ATTENDUE})
    assert collecte(replace(profil, types={"volume": type_}), [brut])["statut"] == "partielle"


def test_provisionnement_exige_une_comparaison_autorisee(profil):
    brut = volume()
    physique = portee(nature="physique", code="pool")
    brut["capacites"][PHYSIQUE] = capacite(10, physique)
    brut["capacites"][PROVISIONNEE] = capacite(15)
    brut["occupation"][PROVISION] = taux(PROVISIONNEE, PHYSIQUE, reference=physique)
    demande = {"volumes": frozenset({PHYSIQUE, PROVISIONNEE, PROVISION})}
    resultat = collecte(profil, [brut], demande=demande)
    assert volumes_du(resultat)[0]["occupation"][PROVISION]["valeur"] == 15000
    type_ = replace(profil.types["volume"], taux={})
    resultat = collecte(replace(profil, types={"volume": type_}), [brut], demande=demande)
    assert volumes_du(resultat)[0]["occupation"][PROVISION] == qualifie("inconnu")
    assert [d["code"] for d in resultat["diagnostics"]] == ["taux_incompatible"]


@pytest.mark.parametrize("modification", ["cle", "champ", "mesure", "identifiant", "provenance", "sante", "taux", "etat"])
def test_validation_stricte_et_sans_echo(profil, modification):
    brut = volume()
    demande = DEMANDE
    marqueur = "chaîne-brute-à-masquer"
    if modification == "cle":
        brut[marqueur] = marqueur  # La clé et la valeur ne doivent pas apparaître dans l'erreur.
    elif modification == "champ":
        del brut["sante"]
    elif modification == "mesure":
        brut["capacites"][TOTAL]["provenance"]["perimetre_mesure"]["portee"] = marqueur
    elif modification == "identifiant":
        brut["identite"]["identifiant_natif"] = marqueur
    elif modification == "provenance":
        del brut["capacites"][TOTAL]["provenance"]
    elif modification == "sante":
        brut["sante"] = qualifie("connu", "inconnu", provenance())
        demande = {"volumes": frozenset({"sante"})}
    elif modification == "taux":
        brut["occupation"][REEL] = {**taux(), "valeur": 123}
        demande = {"volumes": frozenset({REEL})}
    else:
        brut["capacites"][TOTAL] = qualifie("inconnu", marqueur)
    with pytest.raises(ValueError) as erreur:
        collecte(profil, [brut], demande=demande)
    assert marqueur not in str(erreur.value)


def test_tri_deterministe(profil):
    volumes = [volume("002"), volume("001")]
    relations = [lien("declaree", identite(nom)) for nom in ("zz", "aa")]
    for brut in volumes:
        brut["relations"] = qualifie("connu", list(relations), provenance())
    demande = {"volumes": frozenset({"relations"})}
    diagnostics = [{"section": "volumes", "code": code} for code in ("inventaire", "delai_depasse")]
    resultat = collecte(profil, volumes, demande=demande, diagnostics=diagnostics)
    volumes.reverse()
    diagnostics.reverse()
    for brut in volumes:
        brut["relations"]["valeur"].reverse()
    inverse = collecte(profil, volumes, demande=demande, diagnostics=diagnostics)
    assert json.dumps(resultat) == json.dumps(inverse)


def profil_relation_externe(profil):
    type_ = profil.types["volume"]
    regle = replace(type_.relations["adosse_a"], provenances_externes={
        ("truenas", "exemple", "confirmee", "inventaire_externe"): {"reference_externe"},
        ("truenas", "exemple", "declaree", "inventaire_externe"): set(),
    })
    type_ = replace(type_, relations={"adosse_a": regle, "autre_lien": type_.relations["adosse_a"]})
    return replace(profil, types={"volume": type_})


def relation_externe(etat="confirmee"):
    resultat = lien(etat, identite("002", "truenas"))
    resultat["provenance"] = {"source": "truenas", "equipement": "exemple", "methode": "inventaire_externe"}
    if etat == "confirmee":
        resultat["provenance"]["preuve"] = "reference_externe"
    return resultat


@pytest.mark.parametrize("etat", ["confirmee", "declaree"])
def test_provenance_externe_autorisee_pour_une_relation(profil, etat):
    relation = relation_externe(etat)
    brut = volume()
    brut["relations"] = qualifie("connu", [relation], provenance())
    demande = {"volumes": frozenset({"relations"})}
    with pytest.raises(ValueError, match="Provenance externe"):
        collecte(profil, [brut], demande=demande)
    resultat = collecte(profil_relation_externe(profil), [brut], demande=demande)
    assert volumes_du(resultat)[0]["relations"]["valeur"] == [relation]


@pytest.mark.parametrize("champ,valeur", [
    ("source", "pbs"), ("equipement", "autre-equipement"), ("equipement", "invalide\n"),
    ("methode", "autre_methode"), ("preuve", "reference_stable"), ("preuve", None),
    ("etat", "non_resolue"), ("type", "autre_lien"),
])
def test_provenance_externe_hors_autorisation(profil, champ, valeur):
    relation = relation_externe()
    if champ in {"etat", "type"}:
        relation[champ] = valeur
        if champ == "etat":
            relation["cible"] = {"reference_native": "pool"}
            del relation["provenance"]["preuve"]
    else:
        relation["provenance"][champ] = valeur
    brut = volume()
    brut["relations"] = qualifie("connu", [relation], provenance())
    with pytest.raises(ValueError):
        collecte(profil_relation_externe(profil), [brut], demande={"volumes": frozenset({"relations"})})


@pytest.mark.parametrize("champ", ["sante", "relations", TOTAL])
def test_provenance_externe_reste_interdite_hors_du_lien(profil, champ):
    brut = volume()
    externe = {**provenance(), "source": "truenas"}
    if champ == TOTAL:
        brut["capacites"][TOTAL]["provenance"]["source"] = "truenas"
        demande = DEMANDE
    else:
        brut[champ] = qualifie("connu", [] if champ == "relations" else "sain", externe)
        demande = {"volumes": frozenset({champ})}
    with pytest.raises(ValueError, match="Provenance de stockage incohérente"):
        collecte(profil_relation_externe(profil), [brut], demande=demande)


@pytest.mark.parametrize("fait,etat,statut", [
    (True, "non_applicable", "complete"), (False, "connu", "complete"), (None, "inconnu", "indisponible"),
])
def test_applicabilite_d_une_section_selon_un_fait(profil, fait, etat, statut):
    regle = replace(profil.sections["volumes"], faits_booleens={"sans_volumes"},
                    non_applicable=lambda perimetre, faits: faits.get("sans_volumes"))
    profil = replace(profil, sections={**profil.sections, "volumes": regle})
    donnee = section([] if etat == "connu" else None, etat=etat,
                     couverture={"non_applicable": None, "connu": "complete", "inconnu": "inconnue"}[etat])
    if fait is not None:
        donnee["faits"] = {"sans_volumes": fait}
    resultat = collecte(profil, sections={"volumes": donnee})
    assert resultat["statut"] == statut and resultat["sections"]["volumes"]["etat"] == etat
    assert "faits" not in resultat["sections"]["volumes"]
    if fait is None:
        with pytest.raises(ValueError, match="Applicabilité"):
            collecte(profil, sections={"volumes": section(etat="non_applicable", couverture=None)})


@pytest.mark.parametrize("fait,etat,statut", [
    (True, "non_applicable", "complete"), (False, "connu", "complete"), (None, "inconnu", "partielle"),
])
def test_applicabilite_d_un_champ_selon_un_fait(profil, fait, etat, statut):
    type_ = profil.types["volume"]
    total = replace(REGLE_ATTENDUE, non_applicable=lambda identite, faits: faits.get("sans_total"))
    type_ = replace(type_, champs={**type_.champs, TOTAL: total}, faits_booleens={"sans_total"})
    profil = replace(profil, types={"volume": type_})
    brut = volume()
    if fait is not None:
        brut["faits"] = {"sans_total": fait}
    if etat != "connu":
        brut["capacites"][TOTAL] = qualifie(etat)
    resultat = collecte(profil, [brut])
    sortie = volumes_du(resultat)[0]
    assert resultat["statut"] == statut and sortie["capacites"][TOTAL]["etat"] == etat
    assert "faits" not in sortie
    if fait is None:
        brut["capacites"][TOTAL] = qualifie("non_applicable")
        with pytest.raises(ValueError, match="Applicabilité"):
            collecte(profil, [brut])


@pytest.mark.parametrize("faits", [None, [], {"hors_profil": True}, {"autorise": 1},
                                  {"autorise": "true"}, {"autorise": {"brut": True}}])
@pytest.mark.parametrize("niveau", ["section", "ressource"])
def test_faits_hors_schema_refuses(profil, faits, niveau):
    regle = replace(profil.sections["volumes"], faits_booleens={"autorise"})
    type_ = replace(profil.types["volume"], faits_booleens={"autorise"})
    profil = replace(profil, types={"volume": type_}, sections={**profil.sections, "volumes": regle})
    brut = volume()
    donnees = section([brut])
    (donnees if niveau == "section" else brut)["faits"] = faits
    with pytest.raises(ValueError):
        collecte(profil, sections={"volumes": donnees})


@pytest.mark.parametrize("attendu,etat,statut,diagnostic", [
    (False, "inconnu", "complete", False), (False, "indisponible", "complete", True),
    (True, "inconnu", "partielle", False), (True, "indisponible", "partielle", True),
])
def test_niveau_diagnostic_et_completude_des_champs(profil, attendu, etat, statut, diagnostic):
    type_ = profil.types["volume"]
    regle = replace(REGLE_OPTIONNELLE, attendu=attendu)
    type_ = replace(type_, champs={**type_.champs, "sante": regle})
    profil = replace(profil, types={"volume": type_})
    brut = volume()
    brut["sante"] = qualifie(etat)
    resultat = collecte(profil, [brut], demande=DEMANDE if attendu else {"volumes": frozenset({"sante"})})
    assert resultat["statut"] == statut
    assert resultat["diagnostics"] == ([{
        "section": "volumes", "champ": "sante", "ressource": identite(),
        "code": "information_indisponible", "niveau": "erreur",
    }] if diagnostic else [])


@pytest.mark.parametrize("etat,ressources,nombre,couverture,code,statut,sortie", [
    ("connu", [], 0, "complete", None, "complete", []),
    ("connu", [], 0, "limitee", "couverture_limitee", "partielle", []),
    ("inconnu", None, 0, "inconnue", "couverture_non_etablie", "indisponible", None),
    ("connu", [], 1, "complete", "lignes_rejetees", "indisponible", None),
    ("indisponible", None, 0, "inconnue", "delai_depasse", "indisponible", None),
])
def test_distinction_des_observations_vides(profil, etat, ressources, nombre, couverture, code, statut, sortie):
    diagnostic = []
    perimetre = {}
    if code == "couverture_limitee":
        perimetre = {"visibilite": "visible_par_compte", "visibilite_demandee": "cible"}
    if code and code != "couverture_non_etablie":
        diagnostic = [{"section": "volumes", "code": code}]
        if nombre:
            diagnostic[0]["nombre"] = nombre
    resultat = collecte(profil, sections={"volumes": section(ressources, etat, nombre, couverture)},
                        diagnostics=diagnostic, perimetre=perimetre)
    observee = resultat["sections"]["volumes"]
    assert (resultat["statut"], observee["ressources"], observee["couverture"]) == (statut, sortie, couverture)
    assert observee["etat"] == ("indisponible" if nombre else etat)
    assert code is None or code in {d["code"] for d in resultat["diagnostics"]}
    if couverture == "limitee":
        with pytest.raises(ValueError, match="Diagnostic de couverture manquant"):
            collecte(profil, sections={"volumes": section([], couverture="limitee")}, perimetre=perimetre)


def test_profil_detache_des_collections_d_origine(profil):
    type_initial = profil.types["volume"]
    methodes = {MESURE, CALCUL}
    etats = set(ETATS_INFORMATION)
    faits = {"sans_total"}
    confirmation = {"reference_externe"}
    autorisations = {("truenas", "exemple", "confirmee", "inventaire_externe"): confirmation}
    relations = {"adosse_a": replace(type_initial.relations["adosse_a"], provenances_externes=autorisations)}
    champs = {**type_initial.champs, TOTAL: replace(REGLE_ATTENDUE, etats=etats, methodes=methodes)}
    signature = [MESURE, "volume", "logique"]
    calculs = [RegleTaux(CALCUL, TOTAL, signature, signature)]
    taux_origine = {REEL: calculs}
    type_ = replace(type_initial, champs=champs, relations=relations, faits_booleens=faits, taux=taux_origine)
    sections = dict(profil.sections)
    types = {"volume": type_}
    diagnostics = dict(profil.diagnostics)
    types_externes = {"volume": IDENTIFIANT}
    cibles_externes = {"truenas": (IDENTIFIANT, types_externes)}
    profil = replace(profil, sections=sections, types=types, methodes=methodes,
                     diagnostics=diagnostics, cibles_externes=cibles_externes)
    brut = volume()
    brut["faits"] = {"sans_total": False}
    brut["occupation"][REEL] = taux()
    brut["relations"] = qualifie("connu", [relation_externe()], provenance())
    demande = {"volumes": frozenset({REEL, "relations"})}
    diag = [{"section": "volumes", "code": "inventaire"}]
    avant = collecte(profil, [brut], demande=demande, diagnostics=diag)
    for collection in (sections, types, diagnostics, types_externes, cibles_externes, methodes, etats, faits,
                       relations, confirmation, autorisations, champs, calculs, taux_origine, signature):
        collection.clear()
    assert collecte(profil, [brut], demande=demande, diagnostics=diag) == avant
    assert volumes_du(avant)[0]["occupation"][REEL]["valeur"] == 2500
    for mapping, cle in ((profil.sections, "volumes"), (profil.types, "volume"), (type_.champs, TOTAL),
                         (type_.relations["adosse_a"].provenances_externes, ("truenas", "exemple", "confirmee", "inventaire_externe")),
                         (profil.cibles_externes["truenas"][1], "volume")):
        with pytest.raises(TypeError):
            del mapping[cle]
    assert isinstance(profil.methodes, frozenset)
    assert isinstance(type_.taux[REEL], tuple)
    assert isinstance(type_.taux[REEL][0].numerateur, tuple)


def avec_extensions(profil, *, metriques=None, attributs=None):
    type_ = profil.types["volume"]
    return replace(profil, types={"volume": replace(type_, metriques=metriques or {}, attributs=attributs or {})})


def metrique(valeur, observation="instantane-1", **details):
    return qualifie("connu", valeur, provenance(perimetre_mesure=portee(), observation=observation, **details))


@pytest.mark.parametrize("nom,valeur,sortie", [
    ("inodes_totaux", 0, "0"), ("inodes_totaux", CAPACITE_MAX, str(CAPACITE_MAX)),
    ("inodes_disponibles", 2**53 + 1, "9007199254740993"),
    ("espace_libre_non_disponible_octets", 4096, "4096"),
    ("reservation_octets", 0, "0"), ("reservation_reference_octets", 1, "1"),
    ("quota_reference_octets", {"mode": "illimite"}, {"mode": "illimite"}),
    ("quota_octets", {"mode": "borne", "octets": 0}, {"mode": "borne", "octets": "0"}),
    ("quota_octets", {"mode": "borne", "octets": CAPACITE_MAX}, {"mode": "borne", "octets": str(CAPACITE_MAX)}),
    ("ratio_compression_rapporte", "1.23445", 12345), ("ratio_compression_rapporte", "1.25", 12500),
    ("occupation_data_rapportee", "0.005", 1), ("occupation_data_rapportee", "100.000", 10000),
    ("occupation_metadonnees_rapportee", "1.004999", 100),
    *((nom, valeur, str(valeur)) for nom in MESURES_ESPACE for valeur in (0, 4096, 2**53 + 1, CAPACITE_MAX)),
])
def test_metriques_exactes_et_serialisables(profil, nom, valeur, sortie):
    profil = avec_extensions(profil, metriques={nom: REGLE_ATTENDUE})
    brut = volume()
    info = metrique(valeur, observation="instantane-1")
    brut["metriques"] = {nom: info}
    resultat = collecte(profil, [brut])
    observee = volumes_du(json.loads(json.dumps(resultat, allow_nan=False)))[0]["metriques"][nom]
    assert observee == {**info, "valeur": sortie}
    assert type(observee["valeur"]) is type(sortie)
    assert resultat["statut"] == "complete"


@pytest.mark.parametrize("nom,valeur", [
    ("inodes_utilises", True), ("inodes_utilises", -1), ("inodes_utilises", 1.0),
    ("inodes_totaux", 2**128), ("inodes_totaux", "1"), ("reservation_octets", None),
    ("quota_octets", {"mode": "illimite", "octets": 0}), ("quota_octets", {"mode": "borne"}),
    ("quota_octets", {"mode": "borne", "octets": True}), ("quota_octets", {"mode": "borne", "octets": "1"}),
    ("quota_octets", 1), ("ratio_compression_rapporte", "0.00001"),
    ("ratio_compression_rapporte", "900719925474.0992"), ("ratio_compression_rapporte", 1.25),
    ("occupation_data_rapportee", "100.00001"), ("occupation_data_rapportee", "1e1"),
    ("occupation_metadonnees_rapportee", "1%"), ("occupation_metadonnees_rapportee", "1\n"),
    *((nom, valeur) for nom in MESURES_ESPACE for valeur in (2**128, -1, True, 1.0, "1")),
])
def test_metriques_invalides(profil, nom, valeur):
    profil = avec_extensions(profil, metriques={nom: REGLE_ATTENDUE})
    brut = volume()
    brut["metriques"] = {nom: metrique(valeur)}
    with pytest.raises(ValueError):
        collecte(profil, [brut])


@pytest.mark.parametrize("valeurs,dernier_instantane,valide", [
    ((100, 50, 45), "instantane-1", True), ((100, 50, 60), "instantane-1", False),
    ((100, 101, 0), "instantane-1", False), ((100, 0, 101), "instantane-1", False),
    ((0, 0, 0), "instantane-1", True), ((100, 50, 60), "instantane-2", True),
])
def test_coherence_des_inodes_par_observation(profil, valeurs, dernier_instantane, valide):
    noms = ("inodes_totaux", "inodes_utilises", "inodes_disponibles")
    profil = avec_extensions(profil, metriques=dict.fromkeys(noms, REGLE_ATTENDUE))
    brut = volume()
    brut["metriques"] = {
        nom: metrique(valeur, observation=instantane)
        for nom, valeur, instantane in zip(noms, valeurs, ("instantane-1", "instantane-1", dernier_instantane))
    }
    if valide:
        assert collecte(profil, [brut])["statut"] == "complete"
    else:
        with pytest.raises(ValueError, match="inodes incohérents"):
            collecte(profil, [brut])


@pytest.mark.parametrize("nom", ["inodes_totaux", "inodes_utilises", "inodes_disponibles"])
def test_compteur_d_inodes_connu_sans_observation(profil, nom):
    profil = avec_extensions(profil, metriques={nom: REGLE_ATTENDUE})
    brut = volume()
    brut["metriques"] = {nom: metrique(1)}
    del brut["metriques"][nom]["provenance"]["observation"]
    with pytest.raises(ValueError, match="identifiant d’observation"):
        collecte(profil, [brut])


def test_coherence_des_inodes_sur_le_meme_perimetre(profil):
    profil = avec_extensions(profil, metriques=dict.fromkeys(("inodes_totaux", "inodes_utilises"), REGLE_ATTENDUE))
    brut = volume()
    total, utilises = metrique(1), metrique(2)
    brut["metriques"] = {"inodes_totaux": total, "inodes_utilises": utilises}
    utilises["provenance"]["perimetre_mesure"] = portee(code="pool")
    assert collecte(profil, [brut])["statut"] == "complete"
    utilises["provenance"]["perimetre_mesure"] = portee()
    utilises["provenance"]["methode"] = CALCUL
    with pytest.raises(ValueError, match="inodes incohérents"):
        collecte(profil, [brut])


@pytest.mark.parametrize("nom", ("inodes_disponibles", *MESURES_ESPACE))
@pytest.mark.parametrize("modification", ["sans_provenance", "sans_perimetre", "portee", "identite", "methode", "unite", "operandes"])
def test_provenance_des_metriques(profil, nom, modification):
    regle = replace(REGLE_ATTENDUE, portees={"volume"}, methodes={MESURE})
    profil = avec_extensions(profil, metriques={nom: regle})
    brut = volume()
    info = metrique(1)
    origine = info["provenance"]
    if modification == "sans_provenance":
        del info["provenance"]
    elif modification == "sans_perimetre":
        del origine["perimetre_mesure"]
    elif modification == "portee":
        origine["perimetre_mesure"]["portee"] = "pool"
    elif modification == "identite":
        origine["perimetre_mesure"]["ressource"] = identite("002")
    elif modification == "methode":
        origine["methode"] = CALCUL
    elif modification == "unite":
        info["unite"] = "octet"
    else:
        origine["operandes"] = {}
    brut["metriques"] = {nom: info}
    with pytest.raises(ValueError):
        collecte(profil, [brut])


def test_ratio_rapporte_independant_du_taux_calcule(profil):
    nom = "occupation_data_rapportee"
    profil = avec_extensions(profil, metriques={nom: REGLE_ATTENDUE})
    brut = volume(utilisee=1, total=4)
    brut["metriques"] = {nom: metrique("31.25")}
    brut["occupation"][REEL] = taux()
    sortie = volumes_du(collecte(profil, [brut], demande={"volumes": frozenset({REEL})}))[0]
    assert sortie["occupation"][REEL]["valeur"] == 2500
    assert sortie["metriques"][nom]["valeur"] == 3125
    assert "operandes" not in sortie["metriques"][nom]["provenance"]


@pytest.mark.parametrize("nom,valeur", [
    ("nom", "pool/dataset-exemple"), ("modele", "Disque Exemple 2 To"), ("type_fs", "ext4"),
    ("genre_bloc", "device_mapper"), ("amovible", False), ("lecture_seule", True),
    ("nom", "tank"), ("nom", "tank/donnees"), ("nom", "tank/donnees/documents"),
    ("nom", "tank/volumes/vm-100-disk-0"),
])
def test_attributs_autorises(profil, nom, valeur):
    profil = avec_extensions(profil, attributs={nom: REGLE_ATTENDUE})
    brut = volume()
    info = qualifie("connu", valeur, provenance())
    brut["attributs"] = {nom: info}
    assert volumes_du(collecte(profil, [brut]))[0]["attributs"] == {nom: info}


@pytest.mark.parametrize("nom,valeur", [
    ("modele", "x" * 129), ("modele", "modèle\nprivé"), ("nom", "serveur:/partage"),
    ("nom", "//serveur/partage"), ("nom", "/chemin/image.loop"),
    ("type_fs", "ext4 rw"), ("genre_bloc", "x" * 65), ("amovible", 1), ("lecture_seule", "true"),
])
def test_attributs_invalides_sans_echo(profil, nom, valeur):
    profil = avec_extensions(profil, attributs={nom: REGLE_ATTENDUE})
    brut = volume()
    brut["attributs"] = {nom: qualifie("connu", valeur, provenance())}
    with pytest.raises(ValueError) as erreur:
        collecte(profil, [brut])
    if isinstance(valeur, str):
        assert valeur not in str(erreur.value)


@pytest.mark.parametrize("chemin,local,valide", [
    ("/", True, True), ("/racine-libre/chemin local", True, True), ("/mnt/partage", False, False),
    ("relatif", True, False), ("/mnt/../mnt", True, False), ("/mnt/\nabc", True, False),
    ("/" + "é" * 2048, True, False),
])
def test_point_de_montage_local(profil, chemin, local, valide):
    type_ = replace(profil.types["volume"], faits_booleens={"montage_local"},
                    attributs={"point_montage_local": REGLE_ATTENDUE})
    profil = replace(profil, types={**profil.types, "montage": type_}, sections={
        **profil.sections, "volumes": replace(profil.sections["volumes"], types={"montage"}),
    })
    brut = volume()
    brut["identite"]["type_ressource"] = "montage"
    brut["faits"] = {"montage_local": local}
    brut["attributs"] = {"point_montage_local": qualifie("connu", chemin, provenance())}
    if valide:
        assert volumes_du(collecte(profil, [brut]))[0]["attributs"]["point_montage_local"]["valeur"] == chemin
    else:
        with pytest.raises(ValueError, match="Point de montage"):
            collecte(profil, [brut])


@pytest.mark.parametrize("cle", ["numero_serie", "wwn", "source_nfs", "source_cifs", "options_montage", "fichier_loop", "secret"])
def test_champs_sensibles_inadmissibles_dans_les_extensions(profil, cle):
    with pytest.raises(ValueError, match="Extension hors du profil"):
        avec_extensions(profil, attributs={cle: REGLE_OPTIONNELLE})
    profil = avec_extensions(profil, attributs={"nom": REGLE_OPTIONNELLE})
    brut = volume()
    brut["attributs"] = {"nom": qualifie("non_demande"), cle: "marqueur-confidentiel"}
    with pytest.raises(ValueError) as erreur:
        collecte(profil, [brut])
    assert "marqueur-confidentiel" not in str(erreur.value)


@pytest.mark.parametrize("nom", ("inodes_totaux", *MESURES_ESPACE))
def test_extensions_applicabilite_completude_et_diagnostics(profil, nom):
    type_ = profil.types["volume"]
    regle = replace(REGLE_ATTENDUE, non_applicable=lambda identite, faits: faits.get("sans_mesure"))
    type_ = replace(type_, faits_booleens={"sans_mesure"}, metriques={nom: regle},
                    attributs={"modele": REGLE_OPTIONNELLE})
    profil = replace(profil, types={"volume": type_}, diagnostics={
        **profil.diagnostics, "modele_inconnu": RegleDiagnostic("information", False, {"champ"}),
    })
    brut = volume()
    brut["faits"] = {"sans_mesure": False}
    brut["metriques"] = {nom: qualifie("indisponible")}
    brut["attributs"] = {"modele": qualifie("inconnu")}
    demande = {"volumes": frozenset({"attributs.modele"})}
    diagnostic = {"section": "volumes", "code": "modele_inconnu", "champ": "attributs.modele", "ressource": identite()}
    resultat = collecte(profil, [brut], demande=demande, diagnostics=[diagnostic])
    assert resultat["statut"] == "partielle"
    assert [(d["champ"], d["niveau"]) for d in resultat["diagnostics"]] == [
        (f"metriques.{nom}", "erreur"), ("attributs.modele", "information"),
    ]
    brut["faits"]["sans_mesure"] = True
    with pytest.raises(ValueError, match="Applicabilité"):
        collecte(profil, [brut], demande=demande)
    brut["metriques"][nom] = qualifie("non_applicable")
    brut["attributs"]["modele"] = qualifie("indisponible")
    assert collecte(profil, [brut], demande=demande)["statut"] == "complete"
    with pytest.raises(ValueError):
        collecte(profil, [brut], demande=demande, diagnostics=[{**diagnostic, "champ": "modele"}])


def test_extensions_profil_immuable_et_tri_deterministe(profil):
    metriques = dict.fromkeys(("reservation_octets", "inodes_totaux"), REGLE_ATTENDUE)
    attributs = dict.fromkeys(("nom", "modele"), REGLE_ATTENDUE)
    profil = avec_extensions(profil, metriques=metriques, attributs=attributs)
    metriques.clear()
    attributs.clear()
    with pytest.raises(TypeError):
        profil.types["volume"].metriques["inodes_totaux"] = REGLE_OPTIONNELLE
    with pytest.raises(TypeError):
        profil.types["volume"].attributs["nom"] = REGLE_OPTIONNELLE
    brut = volume()
    brut["metriques"] = {"reservation_octets": metrique(1), "inodes_totaux": metrique(10)}
    brut["attributs"] = {"nom": qualifie("connu", "volume-exemple", provenance()),
                         "modele": qualifie("connu", "Modèle exemple", provenance())}
    avant = json.dumps(collecte(profil, [brut]))
    for groupe in ("metriques", "attributs"):
        brut[groupe] = dict(reversed(list(brut[groupe].items())))
    assert json.dumps(collecte(profil, [brut])) == avant


def test_sortie_historique_inchangee(profil):
    brut = volume()
    attendu = {
        "identite": identite(),
        "capacites": {nom: dict(brut["capacites"][nom]) for nom in sorted(brut["capacites"])},
        "occupation": {nom: brut["occupation"][nom] for nom in sorted(brut["occupation"])},
    }
    attendu["capacites"][TOTAL]["valeur"] = "4"
    attendu["capacites"][UTILISEE]["valeur"] = "1"
    for nom in ("disponibilite", "etat_administratif", "etat_natif", "relations", "sante"):
        attendu[nom] = qualifie("non_demande")
    resultat = {
        "statut": "complete", "perimetre": PERIMETRE,
        "sections": {"pools": section(etat="non_demande", couverture=None), "volumes": section([attendu])},
        "diagnostics": [],
    }
    assert json.dumps(collecte(profil, [brut])) == json.dumps(resultat)
    for groupe in ("metriques", "attributs"):
        with pytest.raises(ValueError):
            collecte(profil, [{**brut, groupe: {}}])


@pytest.mark.parametrize("nom", MESURES_ESPACE)
def test_compteur_espace_inconnu_ou_non_demande(profil, nom):
    brut = volume()
    attendu = avec_extensions(profil, metriques={nom: REGLE_ATTENDUE})
    brut["metriques"] = {nom: qualifie("inconnu")}
    resultat = collecte(attendu, [brut])
    assert resultat["statut"] == "partielle"
    assert volumes_du(resultat)[0]["metriques"][nom] == qualifie("inconnu")
    assert resultat["diagnostics"] == []

    facultatif = avec_extensions(profil, metriques={nom: REGLE_OPTIONNELLE})
    brut["metriques"][nom] = qualifie("non_demande")
    resultat = collecte(facultatif, [brut])
    assert resultat["statut"] == "complete"
    assert volumes_du(resultat)[0]["metriques"][nom] == qualifie("non_demande")
    with pytest.raises(ValueError, match="demande"):
        collecte(attendu, [brut])


@pytest.mark.parametrize("nom", MESURES_ESPACE)
def test_compteur_espace_hors_profil_rejete(profil, nom):
    brut = volume()
    brut["metriques"] = {"inodes_totaux": metrique(1), nom: metrique(2)}
    profil_existant = avec_extensions(profil, metriques={"inodes_totaux": REGLE_ATTENDUE})
    with pytest.raises(ValueError, match="Structure de stockage invalide"):
        collecte(profil_existant, [brut])
    del brut["metriques"][nom]
    assert volumes_du(collecte(profil_existant, [brut]))[0]["metriques"] == {
        "inodes_totaux": {**metrique(1), "valeur": "1"},
    }


@pytest.mark.parametrize("reference,logique", [(500, 300), (300, 500)])
def test_espaces_reference_et_logique_independants_des_capacites(profil, reference, logique):
    profil = avec_extensions(profil, metriques=dict.fromkeys(MESURES_ESPACE, REGLE_ATTENDUE))
    brut = volume(utilisee=70, total=100)
    brut["metriques"] = dict(zip(MESURES_ESPACE, (metrique(reference), metrique(logique))))
    resultat = collecte(profil, [brut])
    sortie = volumes_du(resultat)[0]
    assert resultat["statut"] == "complete" and resultat["diagnostics"] == []
    assert sortie["capacites"][UTILISEE]["valeur"] == "70"
    assert sortie["capacites"][PHYSIQUE] == qualifie("non_demande")
    assert {nom: info["valeur"] for nom, info in sortie["metriques"].items()} == dict(
        zip(MESURES_ESPACE, (str(reference), str(logique))),
    )


def test_relations_partielles_degradent_le_statut_sans_diagnostic(profil):
    brut = volume()
    brut["relations"] = {**qualifie("connu", [lien("declaree")], provenance()), "completude": "partielle"}
    cible = volume("002")
    cible["relations"] = qualifie("connu", [], provenance())
    demande = {"volumes": frozenset({"relations"})}
    resultat = collecte(profil, [brut, cible], demande=demande)
    partielle, vide = (r["relations"] for r in volumes_du(resultat))
    assert partielle == brut["relations"]
    assert vide == cible["relations"]
    assert resultat["diagnostics"] == []
    assert resultat["statut"] == "partielle"


@pytest.mark.parametrize("etat,valeur", [("connu", []), ("inconnu", None)])
def test_relations_vides_et_inconnues_sans_completude(profil, etat, valeur):
    brut = volume()
    brut["relations"] = qualifie(etat, valeur, provenance() if etat == "connu" else None)
    resultat = collecte(profil, [brut], demande={"volumes": frozenset({"relations"})})
    assert volumes_du(resultat)[0]["relations"] == brut["relations"]


@pytest.mark.parametrize("etat,valeur,completude", [
    ("connu", [], "partielle"), ("inconnu", None, "partielle"), ("indisponible", None, "partielle"),
    ("connu", None, "partielle"), ("connu", [lien("declaree")], "complete"),
    ("connu", [lien("declaree")], None), ("connu", [lien("declaree")], []),
    ("connu", [lien("confirmee")], "partielle"),
])
def test_completude_relations_incoherente_refusee(profil, etat, valeur, completude):
    brut = volume()
    brut["relations"] = {**qualifie(etat, valeur, provenance()), "completude": completude}
    with pytest.raises(ValueError):
        collecte(profil, [brut], demande={"volumes": frozenset({"relations"})})


@pytest.mark.parametrize("champ", ["sante", "capacite", "occupation"])
def test_completude_reservee_aux_relations(profil, champ):
    brut = volume()
    info = {"sante": brut["sante"], "capacite": brut["capacites"][TOTAL],
            "occupation": brut["occupation"][REEL]}[champ]
    info["completude"] = "partielle"
    with pytest.raises(ValueError, match="Structure de stockage invalide"):
        collecte(profil, [brut])


def test_profil_historique_refuse_le_groupe_smart(profil):
    brut = volume()
    brut["smart"] = {}
    with pytest.raises(ValueError, match="Structure de stockage invalide"):
        collecte(profil, [brut])


def test_profil_smart_refuse_sur_un_volume_logique(profil):
    from labpilot.stockage.smart.stockage_smart_contrats import ProfilSmart

    type_ = replace(profil.types["volume"], smart=ProfilSmart({"ata"}))
    with pytest.raises(ValueError, match="Profil SMART réservé aux blocs"):
        replace(profil, types={"volume": type_})
