"""Observations SMART synthétiques projetées par le contrat de stockage."""

import json
from copy import deepcopy
from dataclasses import replace

import pytest

from labpilot.stockage.stockage_contrats import RegleSection, construire_resultat_stockage
from labpilot.stockage.linux.stockage_local import _DEMANDE_BLOCS, _PERIMETRE, _PROFIL_BLOCS
from labpilot.stockage.smart.stockage_smart_contrats import ProfilSmart

from tests.stockage.test_stockage_contrats import section


CHAMPS = {
    "sante_smart", "disponibilite_smart", "temperature_celsius", "heures_fonctionnement", "cycles_alimentation",
    "secteurs_realloues", "secteurs_en_attente", "secteurs_non_corrigibles", "usure_ssd_pourcent",
    "reserve_disponible_pourcent", "erreurs_integrite", "avertissements_critiques_nvme",
}
MAX64 = 2**64 - 1
MAX128 = 2**128 - 1


def information(etat="inconnu", valeur=None, **details):
    return {"etat": etat, "valeur": valeur, **details}


def bloc(numero=0):
    identite = {"source": "linux_local", "equipement": "hote_labpilot", "type_ressource": "bloc",
                "identifiant_natif": f"8:{numero}"}
    origine = {**{k: identite[k] for k in ("source", "equipement")}, "methode": "lsblk"}
    return {
        "identite": identite,
        "capacites": {"capacite_totale_octets": information(
            "connu", 4096, provenance={**origine, "perimetre_mesure": {
                "ressource": identite, "portee": "bloc_adressable", "nature": "logique",
            }})},
        **{nom: information("non_demande") for nom in ("sante", "disponibilite", "etat_administratif", "etat_natif")},
        "occupation": {nom: information("non_demande") for nom in ("utilisation_reelle", "provisionnement_logique")},
        "relations": information("connu", [], provenance=origine),
        "attributs": {
            "nom": information("connu", "disque", provenance=origine),
            "genre_bloc": information("connu", "disk", provenance=origine),
            **{nom: information() for nom in ("modele", "amovible", "lecture_seule")},
        },
    }


def avec_smart(brut, technologie="ata", **valeurs):
    identite = brut["identite"]
    provenance = {
        "source": identite["source"], "equipement": identite["equipement"], "methode": f"smartctl_{technologie}",
        "observation": "smart-1", "perimetre_mesure": {
            "ressource": deepcopy(identite), "portee": "smart_physique", "nature": "physique",
        },
    }
    champs = dict.fromkeys(CHAMPS, "inconnu")
    if technologie != "ata":
        champs.update(dict.fromkeys(("secteurs_realloues", "secteurs_en_attente", "secteurs_non_corrigibles"),
                                    "non_applicable"))
    if technologie != "nvme":
        champs["avertissements_critiques_nvme"] = "non_applicable"
    brut["smart"] = {"technologie": technologie, **{nom: information(etat) for nom, etat in champs.items()}}
    if valeurs and "disponibilite_smart" not in valeurs:
        valeurs["disponibilite_smart"] = "accessible"
    for nom, valeur in valeurs.items():
        brut["smart"][nom] = information("connu", valeur, provenance=deepcopy(provenance))
    return brut


def couverture(candidats=1, eligibles=1, tentatives=1, observations=1, etat="complete", motifs=()):
    return {
        "candidats": candidats, "eligibles": eligibles, "tentatives": tentatives,
        "observations_exploitables": observations, "couverture": etat, "motifs": list(motifs),
    }


def profil_smart(technologies=("ata", "sas", "nvme"), metriques_documentees=None):
    profil = _PROFIL_BLOCS
    methodes = profil.methodes | {f"smartctl_{tech}" for tech in technologies}
    types = {**profil.types, "bloc": replace(
        profil.types["bloc"], smart=ProfilSmart(technologies, metriques_documentees or {}),
    )}
    return replace(
        profil, types=types, methodes=methodes, portees=profil.portees | {"smart_physique"},
        sections={"blocs": replace(profil.sections["blocs"], methodes=methodes)},
    )


def construire(ressources, resume=None, *, profil=None, section_blocs=None, diagnostics=()):
    return construire_resultat_stockage(
        profil or profil_smart(), dict(_PERIMETRE), _DEMANDE_BLOCS,
        {"blocs": section(ressources) if section_blocs is None else section_blocs}, list(diagnostics),
        couverture_smart=resume,
    )


def premier_bloc(resultat):
    return resultat["sections"]["blocs"]["ressources"][0]


def test_projection_smart_independante_et_retrocompatible():
    brut = avec_smart(bloc(), sante_smart="critique", temperature_celsius=-12, cycles_alimentation=0)
    copie = deepcopy(brut)
    resultat = construire([brut], couverture())
    observe = premier_bloc(resultat)
    historique = premier_bloc(construire([bloc()], profil=_PROFIL_BLOCS))
    assert json.dumps({k: v for k, v in observe.items() if k != "smart"}) == json.dumps(historique)
    assert resultat["statut"] == "complete" and resultat["diagnostics"] == []
    assert observe["smart"]["sante_smart"]["valeur"] == "critique"
    assert observe["smart"]["cycles_alimentation"]["valeur"] == "0"
    assert observe["smart"]["heures_fonctionnement"] == information()
    assert observe["smart"]["avertissements_critiques_nvme"] == information("non_applicable")
    assert observe["smart"]["temperature_celsius"]["valeur"] == -12
    assert brut == copie


@pytest.mark.parametrize("profil_autorise,active", [(False, False), (False, True), (True, False)])
def test_extension_smart_rejetee_sans_profil_et_demande(profil_autorise, active):
    profil = profil_smart() if profil_autorise else _PROFIL_BLOCS
    with pytest.raises(ValueError):
        construire([avec_smart(bloc(), cycles_alimentation=1)], couverture() if active else None, profil=profil)


def test_refus_smart_sur_partition():
    partition = avec_smart(bloc(), cycles_alimentation=1)
    partition["identite"]["type_ressource"] = "partition"
    partition["capacites"]["capacite_totale_octets"]["provenance"]["perimetre_mesure"]["ressource"] = partition["identite"]
    with pytest.raises(ValueError, match="SMART hors du profil de la ressource"):
        construire([partition], couverture())


def test_technologie_connue_mais_non_demandee_ne_degrade_pas():
    brut = bloc()
    brut["smart"] = {"technologie": "sas", **{nom: information("non_demande") for nom in CHAMPS}}
    resultat = construire([brut], couverture(1, 0, 0, 0), profil=profil_smart(("ata",)))
    assert resultat["statut"] == "complete"
    brut["smart"]["sante_smart"] = information()
    with pytest.raises(ValueError, match="Technologie SMART non demandée"):
        construire([brut], couverture(1, 0, 0, 0), profil=profil_smart(("ata",)))


@pytest.mark.parametrize("tech,champ,valeur,attendu", [
    ("ata", "temperature_celsius", -273, -273), ("sas", "temperature_celsius", 1000, 1000),
    ("ata", "secteurs_realloues", MAX64, str(MAX64)), ("sas", "erreurs_integrite", MAX64, str(MAX64)),
    ("nvme", "heures_fonctionnement", MAX128, str(MAX128)),
    ("nvme", "cycles_alimentation", 2**53 + 1, str(2**53 + 1)),
    ("nvme", "usure_ssd_pourcent", 101, 101), ("nvme", "usure_ssd_pourcent", 255, 255),
    ("nvme", "avertissements_critiques_nvme", 255, 255), ("ata", "reserve_disponible_pourcent", 100, 100),
    ("ata", "usure_ssd_pourcent", 100, 100), ("sas", "usure_ssd_pourcent", 0, 0),
])
def test_bornes_valeurs_exactes(tech, champ, valeur, attendu):
    profil = profil_smart(metriques_documentees={
        "ata": {"secteurs_realloues", "reserve_disponible_pourcent", "usure_ssd_pourcent"},
        "sas": {"erreurs_integrite", "usure_ssd_pourcent"},
    })
    resultat = construire([avec_smart(bloc(), tech, **{champ: valeur})], couverture(), profil=profil)
    assert premier_bloc(resultat)["smart"][champ]["valeur"] == attendu


@pytest.mark.parametrize("tech,champ,valeur", [
    ("ata", "temperature_celsius", -274), ("ata", "temperature_celsius", 1001),
    ("ata", "heures_fonctionnement", -1), ("ata", "heures_fonctionnement", 2**64),
    ("sas", "cycles_alimentation", 2**64), ("nvme", "erreurs_integrite", 2**128),
    ("nvme", "erreurs_integrite", True), ("ata", "secteurs_en_attente", 0.0),
    ("nvme", "cycles_alimentation", "001"), ("ata", "secteurs_realloues", "1"),
    ("nvme", "usure_ssd_pourcent", 256), ("sas", "usure_ssd_pourcent", 101),
    ("ata", "reserve_disponible_pourcent", 101), ("nvme", "avertissements_critiques_nvme", 256),
    ("nvme", "secteurs_realloues", 1), ("ata", "avertissements_critiques_nvme", 0),
    ("sas", "secteurs_non_corrigibles", 1), ("ata", "sante_smart", "inconnu"),
])
def test_valeurs_invalides(tech, champ, valeur):
    with pytest.raises(ValueError, match="SMART"):
        construire(
            [avec_smart(bloc(), tech, **{champ: valeur})], couverture(), profil=profil_smart(metriques_documentees={
                "ata": {"secteurs_en_attente", "secteurs_realloues", "reserve_disponible_pourcent"},
                "sas": {"usure_ssd_pourcent"},
            }),
        )


def test_usure_ata_sans_semantique_documentee():
    with pytest.raises(ValueError, match="Sémantique de la métrique SMART"):
        construire([avec_smart(bloc(), usure_ssd_pourcent=0)], couverture())


@pytest.mark.parametrize("champ", [
    "serie", "wwn", "diskseq", "chemin", "attributs_bruts", "message_natif",
])
@pytest.mark.parametrize("groupe", ["smart", "information", "provenance"])
def test_champs_sensibles_rejetes_sans_echo(champ, groupe):
    brut = avec_smart(bloc(), cycles_alimentation=1)
    smart = brut["smart"]
    cible = {"smart": smart, "information": smart["cycles_alimentation"],
             "provenance": smart["cycles_alimentation"]["provenance"]}[groupe]
    cible[champ] = "MARQUEUR_PRIVE"
    with pytest.raises(ValueError) as erreur:
        construire([brut], couverture())
    assert "MARQUEUR_PRIVE" not in str(erreur.value)


@pytest.mark.parametrize("modification", [
    {"methode": "smartctl_sas"}, {"source": "autre"}, {"equipement": "autre"},
    {"observation": None}, {"observation": "texte-libre"},
])
def test_provenance_contradictoire(modification):
    brut = avec_smart(bloc(), cycles_alimentation=1)
    brut["smart"]["cycles_alimentation"]["provenance"].update(modification)
    with pytest.raises(ValueError):
        construire([brut], couverture())


def test_provenance_doit_figurer_dans_le_profil_et_la_section():
    brut = avec_smart(bloc(), cycles_alimentation=1)
    profil = profil_smart()
    for ajustement in (
        replace(profil, methodes=frozenset({"lsblk"})),
        replace(profil, sections={"blocs": replace(profil.sections["blocs"], methodes={"lsblk"})}),
    ):
        with pytest.raises(ValueError, match="Code de stockage invalide"):
            construire([brut], couverture(), profil=ajustement)


@pytest.mark.parametrize("cas", ["manquante", "autre_bloc", "logique", "autre_observation", "technologie"])
def test_preuve_de_mesure_invalide(cas):
    brut = avec_smart(bloc(), cycles_alimentation=1, temperature_celsius=20)
    champ = brut["smart"]["cycles_alimentation"]
    if cas == "manquante":
        del champ["provenance"]
    elif cas == "autre_bloc":
        champ["provenance"]["perimetre_mesure"]["ressource"]["identifiant_natif"] = "8:16"
    elif cas == "logique":
        champ["provenance"]["perimetre_mesure"]["nature"] = "logique"
    elif cas == "autre_observation":
        champ["provenance"]["observation"] = "smart-2"
    else:
        brut["smart"]["technologie"] = "usb"
    with pytest.raises(ValueError):
        construire([brut], couverture())


@pytest.mark.parametrize("etat", ["inconnu", "indisponible", "non_applicable", "non_demande", "autre"])
def test_etat_incompatible_avec_une_valeur(etat):
    brut = avec_smart(bloc(), cycles_alimentation=1)
    brut["smart"]["cycles_alimentation"]["etat"] = etat
    with pytest.raises(ValueError, match="SMART"):
        construire([brut], couverture())


def test_smart_non_demande_serialisation_historique_exacte_meme_avec_profil():
    historique = construire([bloc()], profil=_PROFIL_BLOCS)
    assert json.dumps(construire([bloc()])) == json.dumps(historique)
    assert "couverture_smart" not in historique
    assert "smart" not in premier_bloc(historique)


def test_aucun_candidat_atteste():
    resume = couverture(0, 0, 0, 0)
    resultat = construire([], resume)
    assert resultat["statut"] == "complete" and resultat["couverture_smart"] == resume


@pytest.mark.parametrize("resume,blocs,attendus", [
    (couverture(1, 0, 0, 0, "inconnue", ("eligibilite_indeterminee",)), [bloc()],
     {"smart_eligibilite_indeterminee"}),
    (couverture(1, 1, 0, 0, "limitee", ("collecte_empechee",)), [bloc()], {"smart_collecte_empechee"}),
    (couverture(1, 1, 1, 0, "limitee", ("collecte_empechee",)), [bloc()], {"smart_collecte_empechee"}),
    (couverture(3, 3, 2, 2, "limitee", ("quota",)),
     [avec_smart(bloc(), cycles_alimentation=1), avec_smart(bloc(16), cycles_alimentation=1), bloc(32)], {"smart_quota"}),
    (couverture(2, 2, 1, 1, "limitee", ("budget",)),
     [avec_smart(bloc(), cycles_alimentation=1), bloc(16)], {"smart_budget"}),
])
def test_couverture_incomplete_preserve_inventaire(resume, blocs, attendus):
    resultat = construire(blocs, resume)
    assert resultat["statut"] == "partielle"
    assert resultat["couverture_smart"] == resume
    assert resultat["sections"]["blocs"]["couverture"] == "complete"
    assert len(resultat["sections"]["blocs"]["ressources"]) == len(blocs)
    assert {d["code"] for d in resultat["diagnostics"]} == attendus
    assert all(set(d) == {"section", "code", "niveau"} for d in resultat["diagnostics"])


def test_inventaire_incertain_interdit_une_couverture_complete_meme_sans_candidat():
    inventaire = section([], couverture="limitee")
    diagnostic = {"section": "blocs", "code": "couverture_limitee"}
    with pytest.raises(ValueError, match="Complétude SMART"):
        construire([], couverture(0, 0, 0, 0), section_blocs=inventaire, diagnostics=[diagnostic])
    resume = couverture(0, 0, 0, 0, "inconnue", ("eligibilite_indeterminee",))
    resultat = construire([], resume, section_blocs=inventaire, diagnostics=[diagnostic])
    assert resultat["sections"]["blocs"]["couverture"] == "limitee"
    assert resultat["couverture_smart"]["couverture"] == "inconnue"


def test_smart_empeche_preserve_une_autre_section_connue():
    profil = profil_smart()
    profil = replace(profil, sections={**profil.sections, "autre": RegleSection({"bloc"}, {"lsblk"})})
    resume = couverture(0, 0, 0, 0, "inconnue", ("eligibilite_indeterminee",))
    resultat = construire_resultat_stockage(
        profil, dict(_PERIMETRE), {**_DEMANDE_BLOCS, "autre": frozenset()},
        {"blocs": section(None, "indisponible", couverture="inconnue"), "autre": section([])},
        [{"section": "blocs", "code": "outil_absent"}], couverture_smart=resume,
    )
    assert resultat["sections"]["autre"]["etat"] == "connu" and resultat["statut"] == "partielle"


@pytest.mark.parametrize("resume", [
    couverture(0, 1, 1, 0, "limitee", ("collecte_empechee",)),
    couverture(1, 1, 2, 0, "limitee", ("collecte_empechee",)),
    couverture(3, 3, 3, 0, "limitee", ("collecte_empechee",)),
    couverture(1, 1, 0, 1, "complete"),
    couverture(1, 1, 1, 1, "complete"),
    couverture(True, 0, 0, 0),
    couverture(-1, 0, 0, 0),
    couverture(2**53, 0, 0, 0),
    couverture(1, 1, 0, 0, "limitee"),
    couverture(1, 1, 0, 0, "limitee", ("quota",)),
    couverture(3, 3, 0, 0, "limitee", ("quota",)),
    couverture(1, 1, 1, 0, "limitee", ("budget",)),
    couverture(0, 0, 0, 0, "inconnue", ("collecte_empechee",)),
    couverture(1, 0, 0, 0, "inconnue", ("eligibilite_indeterminee", "eligibilite_indeterminee")),
    couverture(1, 1, 0, 0, "limitee", ("message natif",)),
    {**couverture(0, 0, 0, 0), "diagnostic": "message natif"},
])
def test_couverture_incoherente_refusee(resume):
    with pytest.raises(ValueError, match="SMART") as erreur:
        construire([bloc()], resume)
    assert "message natif" not in str(erreur.value)


def test_disponibilite_inaccessible_sans_degradation_physique():
    brut = avec_smart(bloc(), disponibilite_smart="inaccessible")
    brut["smart"]["sante_smart"] = information("indisponible")
    resume = couverture(1, 1, 1, 0, "limitee", ("collecte_empechee",))
    resultat = construire([brut], resume)
    observe = premier_bloc(resultat)
    assert observe["smart"]["sante_smart"] == information("indisponible")
    assert observe["sante"] == information("non_demande")
    brut["smart"]["cycles_alimentation"] = information(
        "connu", 0, provenance=brut["smart"]["disponibilite_smart"]["provenance"],
    )
    with pytest.raises(ValueError, match="Disponibilité SMART incompatible"):
        construire([brut], couverture())


def test_diagnostics_smart_ne_peuvent_pas_etre_inventes_par_le_collecteur():
    with pytest.raises(ValueError):
        construire([bloc()], diagnostics=[{"section": "blocs", "code": "smart_budget"}])


def ressource_bloc(genre, numero):
    brut = bloc(numero)
    brut["identite"]["type_ressource"] = genre
    return brut


@pytest.mark.parametrize("ressources,candidats,accepte", [
    ([bloc(), bloc(16)], 100, False),
    ([], 1, False),
    ([bloc(), bloc(16)], 2, True),
    ([bloc(), bloc(16)], 1, True),
    ([bloc(), ressource_bloc("partition", 1), ressource_bloc("device_mapper", 2),
      ressource_bloc("raid_logiciel", 3), ressource_bloc("multipath", 4), ressource_bloc("loop", 5)], 2, False),
])
def test_candidats_bornes_par_les_blocs_inventories(ressources, candidats, accepte):
    resume = couverture(candidats, 0, 0, 0)
    if accepte:
        assert construire(ressources, resume)["couverture_smart"] == resume
    else:
        with pytest.raises(ValueError, match="candidats SMART supérieur aux blocs inventoriés"):
            construire(ressources, resume)


def test_inventaire_incomplet_ne_permet_pas_de_compter_des_blocs_potentiels():
    ressources = [bloc()]
    inventaire = section(ressources, couverture="limitee")
    diagnostics = [{"section": "blocs", "code": "couverture_limitee"}]
    resume = couverture(1, 0, 0, 0, "inconnue", ("eligibilite_indeterminee",))
    resultat = construire(ressources, resume, section_blocs=inventaire, diagnostics=diagnostics)
    assert resultat["sections"]["blocs"]["couverture"] == "limitee"
    assert resultat["couverture_smart"] == resume and resultat["statut"] == "partielle"
    with pytest.raises(ValueError, match="candidats SMART supérieur aux blocs inventoriés"):
        construire(ressources, {**resume, "candidats": 2}, section_blocs=inventaire, diagnostics=diagnostics)


@pytest.mark.parametrize("etat,valeur", [
    ("connu", "accessible"), ("connu", "inaccessible"), ("inconnu", None),
    ("indisponible", None), ("non_applicable", None), ("non_demande", None),
])
@pytest.mark.parametrize("exploitable", [True, False])
def test_disponibilite_smart_conditionne_les_observations(etat, valeur, exploitable):
    brut = avec_smart(bloc(), disponibilite_smart="accessible", **({"temperature_celsius": 20} if exploitable else {}))
    disponibilite = brut["smart"]["disponibilite_smart"]
    brut["smart"]["disponibilite_smart"] = (
        {**disponibilite, "valeur": valeur} if etat == "connu" else information(etat)
    )
    if exploitable and valeur != "accessible":
        with pytest.raises(ValueError, match="Disponibilité SMART incompatible"):
            construire([brut], couverture())
    else:
        resume = couverture() if exploitable else couverture(1, 1, 1, 0, "limitee", ("collecte_empechee",))
        resultat = construire([brut], resume)
        assert premier_bloc(resultat)["disponibilite"] == information("non_demande")
        assert premier_bloc(resultat)["smart"]["disponibilite_smart"] == brut["smart"]["disponibilite_smart"]
        assert resultat["couverture_smart"]["observations_exploitables"] == int(exploitable)


@pytest.mark.parametrize("technologie,champ", [
    ("ata", "secteurs_realloues"), ("ata", "secteurs_en_attente"), ("ata", "secteurs_non_corrigibles"),
    ("ata", "usure_ssd_pourcent"), ("ata", "reserve_disponible_pourcent"), ("ata", "erreurs_integrite"),
    ("sas", "usure_ssd_pourcent"), ("sas", "reserve_disponible_pourcent"), ("sas", "erreurs_integrite"),
])
def test_metrique_dependante_de_la_source_exige_une_autorisation(technologie, champ):
    brut = avec_smart(bloc(), technologie, **{champ: 12})
    with pytest.raises(ValueError, match="Sémantique de la métrique SMART"):
        construire([brut], couverture())
    profil = profil_smart(metriques_documentees={technologie: {champ}})
    smart = premier_bloc(construire([brut], couverture(), profil=profil))["smart"]
    attendu = 12 if champ.endswith("_pourcent") else "12"
    assert smart[champ]["valeur"] == attendu
    brut["smart"][champ] = information("inconnu")
    resultat = construire([brut], couverture(1, 1, 1, 0, "limitee", ("collecte_empechee",)))
    assert premier_bloc(resultat)["smart"][champ] == information("inconnu")


@pytest.mark.parametrize("champ", [
    "usure_ssd_pourcent", "reserve_disponible_pourcent", "erreurs_integrite", "avertissements_critiques_nvme",
])
def test_nvme_standardise_sans_autorisation_supplementaire(champ):
    assert construire([avec_smart(bloc(), "nvme", **{champ: 1})], couverture())["statut"] == "complete"


@pytest.mark.parametrize("autorisations", [
    {"ata": {"inconnue"}}, {"ata": {"temperature_celsius"}}, {"sas": {"secteurs_realloues"}},
    {"nvme": {"reserve_disponible_pourcent"}}, {"usb": {"usure_ssd_pourcent"}},
    {"sas": {"usure_ssd_pourcent"}}, {"ata": "usure_ssd_pourcent"},
])
def test_profil_refuse_les_autorisations_invalides(autorisations):
    with pytest.raises(ValueError, match="SMART hors du profil"):
        ProfilSmart({"ata", "nvme"}, autorisations)


def test_autorisations_semantiques_detachees_et_immuables():
    technologies = {"ata"}
    autorisations = {"ata": ["secteurs_realloues"]}
    profil = ProfilSmart(technologies, autorisations)
    technologies.add("sas")
    autorisations["ata"].append("usure_ssd_pourcent")
    autorisations["sas"] = ["reserve_disponible_pourcent"]
    assert profil.technologies == frozenset({"ata"})
    assert profil.metriques_documentees == {"ata": frozenset({"secteurs_realloues"})}
    with pytest.raises(TypeError):
        profil.metriques_documentees["ata"] = frozenset({"usure_ssd_pourcent"})


def test_observation_ne_peut_pas_s_autoriser_une_metrique():
    brut = avec_smart(bloc(), reserve_disponible_pourcent=50)
    brut["smart"]["reserve_disponible_pourcent"]["metriques_documentees"] = {"ata": ["reserve_disponible_pourcent"]}
    with pytest.raises(ValueError, match="Information SMART invalide"):
        construire([brut], couverture())
