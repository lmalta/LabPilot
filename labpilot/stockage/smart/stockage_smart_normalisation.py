"""Normalisation pure d'une lecture SMART ATA déjà projetée par le collecteur."""

from dataclasses import dataclass
from enum import StrEnum

from labpilot.stockage.smart import stockage_smart_contrats as contrat
from labpilot.stockage.linux.stockage_blocs import _identifiant_bloc
from labpilot.stockage.stockage_contrats import _OBSERVATION_SMART
from labpilot.stockage.linux.stockage_linux_commun import _ANCRAGE
from .stockage_smart import EtatEligibilite
from .stockage_smart_rapport import (
    BitsSmart, CodeSmart, LectureSmart, OrigineVerdictAta, SeuilsAta, masque_sante_coherent,
)


class MotifNormalisationAta(StrEnum):
    NON_DEMANDE = "non_demande"
    NON_ELIGIBLE = "non_eligible"
    ELIGIBILITE_INDETERMINEE = "eligibilite_indeterminee"
    OBSERVATION_ABSENTE = "observation_absente"
    COMMANDE_OU_SOMME_CONTROLE = "commande_ou_somme_controle"


@dataclass(frozen=True)
class NormalisationAta:
    smart: dict
    motif: CodeSmart | MotifNormalisationAta
    origine_verdict: OrigineVerdictAta | None = None


_CODES_EXPLOITABLES = frozenset({CodeSmart.RAPPORT, CodeSmart.RAPPORT_PARTIEL, CodeSmart.RETOUR_INCOHERENT})
_BITS_COLLECTE = BitsSmart.ARGUMENTS | BitsSmart.OUVERTURE_IDENTIFICATION | BitsSmart.COMMANDE_OU_SOMME_CONTROLE
_SEUILS_ACTUELS = frozenset({SeuilsAta.FRANCHISSEMENT_ACTUEL, SeuilsAta.PREPANNE_ACTUELLE})
_MESURES = ("temperature_celsius", "heures_fonctionnement", "cycles_alimentation")


def _groupe(etat):
    smart = {"technologie": "ata"}
    for champ in sorted(contrat._CHAMPS):
        etat_champ = "non_applicable" if champ == "avertissements_critiques_nvme" and etat != "non_demande" else etat
        smart[champ] = {"etat": etat_champ, "valeur": None}
    return smart


def _sante(lecture):
    """Retourne la santé établie et signale les contradictions de preuve."""
    bits, verdict, origine, seuils = lecture.bits, lecture.verdict_rapporte, lecture.origine_verdict, lecture.seuils
    if lecture.code == CodeSmart.RETOUR_INCOHERENT or not masque_sante_coherent(bits, verdict, origine):
        return None, True
    if type(seuils) is not tuple or not seuils or any(type(preuve) is not SeuilsAta for preuve in seuils):
        return None, False
    if SeuilsAta.INCOHERENTS in seuils:
        return None, True
    if type(verdict) is not bool or type(origine) is not OrigineVerdictAta or origine == OrigineVerdictAta.INDETERMINEE:
        return None, False

    complet = SeuilsAta.INDETERMINES not in seuils
    actuel = any(preuve in _SEUILS_ACTUELS for preuve in seuils)
    prepanne_etablie = SeuilsAta.PREPANNE_ACTUELLE in seuils
    historique = SeuilsAta.HISTORIQUE_SEUL in seuils
    if not verdict:
        prepanne = bool(bits & BitsSmart.ATTRIBUT_PREPANNE)
        if (prepanne_etablie and not prepanne) or (complet and prepanne and not prepanne_etablie):
            return None, True
        if origine == OrigineVerdictAta.DIRECT or (prepanne and prepanne_etablie):
            return "critique", False
        return None, False

    marginal = bool(bits & BitsSmart.ATTRIBUT_MARGINAL)
    if prepanne_etablie and origine == OrigineVerdictAta.ATTRIBUTS:
        return None, True
    if actuel:
        return ("degrade", False) if marginal else (None, True)
    if (historique and not marginal) or (complet and marginal and not historique):
        return None, True
    if complet and origine == OrigineVerdictAta.DIRECT:
        return "sain", False
    return None, False


def _mesures_valides(lecture, profil):
    mesures = {}
    for champ in _MESURES:
        valeur = getattr(lecture, champ)
        if valeur is None:
            continue
        try:
            contrat._valider_valeur(champ, valeur, "ata", profil)
        except ValueError:
            continue
        # Le contrat générique sérialise les compteurs une fois, lors de sa projection.
        mesures[champ] = valeur
    return mesures


def _identite_bloc(identite):
    if (
        type(identite) is not dict or identite.keys() != {*_ANCRAGE, "type_ressource", "identifiant_natif"}
        or any(identite[champ] != valeur for champ, valeur in _ANCRAGE.items())
        or identite["type_ressource"] != "bloc"
        or _identifiant_bloc(identite["identifiant_natif"]) is None
    ):
        raise ValueError("Identité de bloc SMART invalide.")
    return identite.copy()


def normaliser_smart_ata(
    lecture: LectureSmart | None, *, identite_bloc: dict, profil: contrat.ProfilSmart,
    observation: str | None = None, demande: bool = True, eligibilite: EtatEligibilite = EtatEligibilite.ELIGIBLE,
) -> NormalisationAta:
    """Construit l'entrée du contrat SMART et conserve séparément le motif interne."""
    if type(eligibilite) is not EtatEligibilite or type(demande) is not bool:
        raise ValueError("Contexte de normalisation SMART invalide.")
    identite = _identite_bloc(identite_bloc)
    if observation is not None and not _OBSERVATION_SMART.accepte(observation):
        raise ValueError("Identifiant d’observation SMART invalide.")
    if not demande or "ata" not in profil.technologies or eligibilite == EtatEligibilite.NON_DEMANDE:
        return NormalisationAta(_groupe("non_demande"), MotifNormalisationAta.NON_DEMANDE)
    if eligibilite == EtatEligibilite.EXCLU:
        return NormalisationAta(_groupe("non_applicable"), MotifNormalisationAta.NON_ELIGIBLE)
    if eligibilite == EtatEligibilite.INDETERMINE:
        return NormalisationAta(_groupe("inconnu"), MotifNormalisationAta.ELIGIBILITE_INDETERMINEE)
    if lecture is None:
        return NormalisationAta(_groupe("inconnu"), MotifNormalisationAta.OBSERVATION_ABSENTE)
    if type(lecture) is not LectureSmart or type(lecture.code) is not CodeSmart:
        raise ValueError("Lecture SMART interne invalide.")

    bits = lecture.bits
    if type(bits) is BitsSmart and bits & BitsSmart.COMMANDE_OU_SOMME_CONTROLE:
        return NormalisationAta(_groupe("indisponible"), MotifNormalisationAta.COMMANDE_OU_SOMME_CONTROLE)
    if lecture.code not in _CODES_EXPLOITABLES:
        return NormalisationAta(_groupe("indisponible"), lecture.code)
    if type(bits) is not BitsSmart or not 0 <= bits <= 255 or bits & _BITS_COLLECTE:
        return NormalisationAta(_groupe("inconnu"), CodeSmart.RETOUR_INCOHERENT)

    groupe = _groupe("inconnu")
    valeurs = _mesures_valides(lecture, profil)
    sante, incoherent = _sante(lecture)
    if sante is not None:
        valeurs["sante_smart"] = sante
    if valeurs:
        if observation is None:
            raise ValueError("Une valeur SMART connue exige une observation.")
        valeurs["disponibilite_smart"] = "accessible"
        for champ, valeur in valeurs.items():
            groupe[champ] = {
                "etat": "connu", "valeur": valeur, "provenance": {
                    **_ANCRAGE, "methode": contrat._METHODES["ata"], "observation": observation,
                    "perimetre_mesure": {"ressource": identite.copy(), "portee": contrat._PORTEE, "nature": "physique"},
                },
            }

    origine = lecture.origine_verdict if type(lecture.origine_verdict) is OrigineVerdictAta else None
    motif = CodeSmart.RETOUR_INCOHERENT if incoherent else lecture.code
    return NormalisationAta(groupe, motif, origine)
