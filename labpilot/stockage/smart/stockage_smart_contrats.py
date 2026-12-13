"""Contrat des observations SMART normalisées et de leur couverture."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType


_METHODES = MappingProxyType({"ata": "smartctl_ata", "sas": "smartctl_sas", "nvme": "smartctl_nvme"})
_PORTEE = "smart_physique"
_SANTE = frozenset({"sain", "degrade", "critique", "hors_ligne"})
_DISPONIBILITE = frozenset({"accessible", "inaccessible"})
_SECTEURS = frozenset({"secteurs_realloues", "secteurs_en_attente", "secteurs_non_corrigibles"})
_METRIQUES_ATA_SAS = frozenset({"usure_ssd_pourcent", "reserve_disponible_pourcent", "erreurs_integrite"})
_METRIQUES_A_DOCUMENTER = MappingProxyType({"ata": _METRIQUES_ATA_SAS | _SECTEURS, "sas": _METRIQUES_ATA_SAS})
_COMPTEURS = _SECTEURS | {"heures_fonctionnement", "cycles_alimentation", "erreurs_integrite"}
_CHAMPS = _COMPTEURS | {
    "sante_smart", "disponibilite_smart", "temperature_celsius", "usure_ssd_pourcent",
    "reserve_disponible_pourcent", "avertissements_critiques_nvme",
}
_MOTIFS = frozenset({"eligibilite_indeterminee", "collecte_empechee", "quota", "budget"})
_COMPTEURS_COUVERTURE = ("candidats", "eligibles", "tentatives", "observations_exploitables")
_MAX_TENTATIVES = 2


@dataclass(frozen=True)
class ProfilSmart:
    """Technologies demandables et métriques à sémantique documentée.

    Le profil autorise l'expression d'une métrique dépendante de sa source.
    La vérification de la sémantique pour un périphérique revient au normalisateur.
    """

    technologies: frozenset[str]
    metriques_documentees: Mapping[str, frozenset[str]] = field(default_factory=dict)

    def __post_init__(self):
        technologies = frozenset(self.technologies)
        if not technologies or not technologies <= _METHODES.keys():
            raise ValueError("Technologie SMART hors du profil.")
        autorisations = self.metriques_documentees
        if not isinstance(autorisations, Mapping) or not (
            autorisations.keys() <= technologies & _METRIQUES_A_DOCUMENTER.keys()
        ):
            raise ValueError("Technologie d’autorisation SMART hors du profil.")
        metriques_documentees = {}
        for technologie, champs in autorisations.items():
            admis = _METRIQUES_A_DOCUMENTER[technologie]
            if not isinstance(champs, (set, frozenset, list, tuple)) or any(
                type(champ) is not str or champ not in admis for champ in champs
            ):
                raise ValueError("Métrique documentée SMART hors du profil.")
            metriques_documentees[technologie] = frozenset(champs)
        object.__setattr__(self, "technologies", technologies)
        object.__setattr__(self, "metriques_documentees", MappingProxyType(metriques_documentees))


def _valider_valeur(champ, valeur, technologie, profil):
    if champ in {"sante_smart", "disponibilite_smart"}:
        choix = _SANTE if champ == "sante_smart" else _DISPONIBILITE
        if type(valeur) is not str or valeur not in choix:
            raise ValueError("État SMART invalide.")
        return valeur

    if (
        champ in _METRIQUES_A_DOCUMENTER.get(technologie, ())
        and champ not in profil.metriques_documentees.get(technologie, ())
    ):
        raise ValueError("Sémantique de la métrique SMART non établie.")

    minimum, maximum = 0, 100
    if champ == "temperature_celsius":
        minimum, maximum = -273, 1000
    elif champ in _COMPTEURS:
        maximum = 2**(128 if technologie == "nvme" else 64) - 1
    elif champ == "avertissements_critiques_nvme" or (champ == "usure_ssd_pourcent" and technologie == "nvme"):
        maximum = 255

    if type(valeur) is not int or not minimum <= valeur <= maximum:
        raise ValueError("Valeur SMART hors limites ou de type invalide.")
    # L'entrée représente un entier exact. Seule la projection convertit en chaîne.
    return str(valeur) if champ in _COMPTEURS else valeur


def _applicable(champ, technologie):
    if champ in _SECTEURS:
        return technologie == "ata"
    if champ == "avertissements_critiques_nvme":
        return technologie == "nvme"
    return True


def projeter_smart(
    donnee, profil: ProfilSmart, etats: frozenset[str],
    valider_provenance: Callable[[object, str], dict],
):
    if type(donnee) is not dict or set(donnee) != _CHAMPS | {"technologie"}:
        raise ValueError("Structure SMART invalide.")
    technologie = donnee["technologie"]
    if type(technologie) is not str or technologie not in _METHODES:
        raise ValueError("Technologie SMART invalide.")

    resultat = {"technologie": technologie}
    observations = set()
    for champ in sorted(_CHAMPS):
        information = donnee[champ]
        if type(information) is not dict or not {"etat", "valeur"} <= information.keys() <= {
            "etat", "valeur", "provenance",
        }:
            raise ValueError("Information SMART invalide.")
        etat, valeur = information["etat"], information["valeur"]
        if type(etat) is not str or etat not in etats:
            raise ValueError("État SMART invalide.")
        if technologie not in profil.technologies and etat != "non_demande":
            raise ValueError("Technologie SMART non demandée.")
        if not _applicable(champ, technologie) and etat not in {"non_applicable", "non_demande"}:
            raise ValueError("Indicateur SMART incompatible avec la technologie.")

        if etat == "connu":
            if "provenance" not in information:
                raise ValueError("Une valeur SMART connue exige une provenance.")
            provenance = valider_provenance(information["provenance"], _METHODES[technologie])
            observations.add(provenance["observation"])
            resultat[champ] = {
                "etat": etat, "valeur": _valider_valeur(champ, valeur, technologie, profil), "provenance": provenance,
            }
        else:
            if valeur is not None or ("provenance" in information and etat in {"non_applicable", "non_demande"}):
                raise ValueError("Information SMART incohérente.")
            resultat[champ] = {"etat": etat, "valeur": None}
            if "provenance" in information:
                provenance = valider_provenance(information["provenance"], _METHODES[technologie])
                observations.add(provenance["observation"])
                resultat[champ]["provenance"] = provenance
    if len(observations) > 1:
        raise ValueError("Observations SMART contradictoires pour un bloc.")
    disponibilite = resultat["disponibilite_smart"]
    if observation_exploitable(resultat) and (disponibilite["etat"], disponibilite["valeur"]) != ("connu", "accessible"):
        raise ValueError("Disponibilité SMART incompatible avec les mesures.")
    return resultat


def observation_exploitable(smart):
    return any(smart[champ]["etat"] == "connu" for champ in _CHAMPS - {"disponibilite_smart"})


def projeter_couverture_smart(donnee, inventaire_complet, observations_reelles, blocs_inventories):
    requis = {*_COMPTEURS_COUVERTURE, "couverture", "motifs"}
    if type(donnee) is not dict or donnee.keys() != requis:
        raise ValueError("Structure de couverture SMART invalide.")
    compteurs = [donnee[champ] for champ in _COMPTEURS_COUVERTURE]
    if any(type(nombre) is not int or not 0 <= nombre <= 2**53 - 1 for nombre in compteurs):
        raise ValueError("Compteur de couverture SMART invalide.")
    candidats, eligibles, tentatives, observations = compteurs
    if not observations <= tentatives <= eligibles <= candidats or tentatives > _MAX_TENTATIVES:
        raise ValueError("Compteurs de couverture SMART incohérents.")
    if candidats > blocs_inventories:
        raise ValueError("Nombre de candidats SMART supérieur aux blocs inventoriés.")
    if observations != observations_reelles:
        raise ValueError("Nombre d’observations SMART incohérent.")

    couverture = donnee["couverture"]
    motifs = donnee["motifs"]
    if type(couverture) is not str or couverture not in {"complete", "limitee", "inconnue"}:
        raise ValueError("Couverture SMART invalide.")
    if type(motifs) is not list or any(type(motif) is not str or motif not in _MOTIFS for motif in motifs):
        raise ValueError("Motif de couverture SMART invalide.")
    motifs_uniques = set(motifs)
    if len(motifs_uniques) != len(motifs):
        raise ValueError("Motif de couverture SMART dupliqué.")
    complete = couverture == "complete"
    incertaine = "eligibilite_indeterminee" in motifs_uniques
    if complete != (not motifs and eligibles == observations and inventaire_complet):
        raise ValueError("Complétude SMART incohérente.")
    if (
        (not inventaire_complet and not incertaine)
        or (not complete and not motifs)
        or (couverture == "inconnue" and (not incertaine or observations != 0))
        or ("quota" in motifs_uniques and not (eligibles > _MAX_TENTATIVES and tentatives < eligibles))
        or ("budget" in motifs_uniques and tentatives == min(eligibles, _MAX_TENTATIVES))
        or ("collecte_empechee" in motifs_uniques and observations == eligibles)
        or (tentatives > observations and "collecte_empechee" not in motifs_uniques)
        or (tentatives < min(eligibles, _MAX_TENTATIVES)
            and not motifs_uniques & {"budget", "collecte_empechee"})
        or (tentatives == _MAX_TENTATIVES < eligibles and "quota" not in motifs_uniques)
    ):
        raise ValueError("Motifs de couverture SMART incohérents.")
    return {**dict(zip(_COMPTEURS_COUVERTURE, compteurs, strict=True)), "couverture": couverture, "motifs": sorted(motifs)}
