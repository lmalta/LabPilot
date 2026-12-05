"""Évaluation prudente de l'applicabilité des critères CPE NVD."""

import re
from typing import Any


STATUTS_APPLICABILITE = {
    "correspondance",
    "non_correspondance",
    "indeterminee",
}


def _resultat(statut: str, criteres: list[dict], justification: str) -> dict:
    return {
        "statut": statut,
        "criteres_examines": criteres,
        "justification": justification,
    }


def _analyser_cpe(cpe: str) -> list[str] | None:
    """Analyse un CPE 2.3 en respectant les séparateurs échappés."""
    if not isinstance(cpe, str) or not cpe.startswith("cpe:2.3:"):
        return None

    composants = []
    composant = []
    echappe = False

    for caractere in cpe[len("cpe:2.3:"):]:
        if echappe:
            composant.append("\\")
            composant.append(caractere)
            echappe = False
        elif caractere == "\\":
            echappe = True
        elif caractere == ":":
            composants.append("".join(composant))
            composant = []
        else:
            composant.append(caractere)

    if echappe:
        return None

    composants.append("".join(composant))

    if len(composants) != 11:
        return None

    if any(not composant for composant in composants):
        return None

    return ["cpe", "2.3", *composants]


def _correspondance_cpe(cpe_cible: str, critere: str) -> bool | None:
    """Compare les composants d'identification du CPE, hors version."""
    cible = _analyser_cpe(cpe_cible)
    reference = _analyser_cpe(critere)

    if cible is None or reference is None:
        return None

    # Le composant version est évalué séparément.
    indices = [2, 3, 4, 6, 7, 8, 9, 10, 11, 12]

    indetermine = False

    for index in indices:
        valeur_cible = cible[index].lower()
        valeur_reference = reference[index].lower()

        if valeur_reference == "*":
            continue

        if valeur_reference == "-":
            if valeur_cible == "-":
                continue
            return False

        if valeur_cible == "-":
            return False

        if valeur_cible == "*":
            indetermine = True
            continue

        if valeur_cible != valeur_reference:
            return False

    return None if indetermine else True


def _version_numerique(version: str) -> tuple[int, ...] | None:
    """
    Convertit uniquement les versions composées de nombres séparés
    par des points, tirets ou underscores.

    Les formats ambigus ne sont volontairement pas comparés.
    """
    if not isinstance(version, str) or not version:
        return None

    if not re.fullmatch(r"[0-9]+(?:[._-][0-9]+)*", version):
        return None

    return tuple(int(part) for part in re.split(r"[._-]", version))


def _comparer_versions(version_a: str, version_b: str) -> int | None:
    """Retourne -1, 0, 1 ou None si la comparaison est incertaine."""
    a = _version_numerique(version_a)
    b = _version_numerique(version_b)

    if a is None or b is None:
        return None

    longueur = max(len(a), len(b))
    a = a + (0,) * (longueur - len(a))
    b = b + (0,) * (longueur - len(b))

    return (a > b) - (a < b)


def _evaluer_critere(
    cpe_cible: str,
    version_installee: str,
    critere: Any,
    criteres_examines: list[dict],
) -> bool | None:
    if not isinstance(critere, dict):
        return None

    cpe = critere.get("criteria")
    vulnerable = critere.get("vulnerable")

    if not isinstance(cpe, str) or not isinstance(vulnerable, bool):
        return None

    if _analyser_cpe(cpe) is None:
        return None

    examen = {
        "cpe": cpe,
        "vulnerable": vulnerable,
        "resultat": "indetermine",
    }

    criteres_examines.append(examen)

    # Un critère environnemental ne peut pas être vérifié avec
    # le seul CPE du logiciel cible.
    if not vulnerable:
        examen["raison"] = "Critère environnemental non vérifiable"
        return None

    correspondance = _correspondance_cpe(cpe_cible, cpe)

    if correspondance is False:
        examen["resultat"] = "non_correspondance"
        examen["raison"] = "CPE différent"
        return False

    if correspondance is None:
        examen["raison"] = "Identification CPE incomplète"
        return None

    version_cpe = _analyser_cpe(cpe)[5]

    if version_cpe == "-":
        examen["resultat"] = "non_correspondance"
        examen["raison"] = "Version CPE non applicable"
        return False

    if version_cpe != "*":
        comparaison = _comparer_versions(version_installee, version_cpe)

        if comparaison is None:
            examen["raison"] = "Version CPE non comparable"
            return None

        if comparaison != 0:
            examen["resultat"] = "non_correspondance"
            examen["raison"] = "Version CPE différente"
            return False

    bornes = [
        ("versionStartIncluding", "min", True),
        ("versionStartExcluding", "min", False),
        ("versionEndIncluding", "max", True),
        ("versionEndExcluding", "max", False),
    ]

    bornes_basses = [
        nom for nom in ("versionStartIncluding", "versionStartExcluding")
        if nom in critere
    ]
    bornes_hautes = [
        nom for nom in ("versionEndIncluding", "versionEndExcluding")
        if nom in critere
    ]

    if len(bornes_basses) > 1 or len(bornes_hautes) > 1:
        examen["raison"] = "Bornes de version contradictoires"
        return None

    if bornes_basses and bornes_hautes:
        borne_basse = critere[bornes_basses[0]]
        borne_haute = critere[bornes_hautes[0]]

        if (
            not isinstance(borne_basse, str)
            or not borne_basse
            or not isinstance(borne_haute, str)
            or not borne_haute
        ):
            examen["raison"] = "Bornes de version invalides"
            return None

        comparaison_bornes = _comparer_versions(
            borne_basse,
            borne_haute,
        )

        if comparaison_bornes is None:
            examen["raison"] = "Bornes de version non comparables"
            return None

        borne_basse_exclusive = bornes_basses[0].endswith("Excluding")
        borne_haute_exclusive = bornes_hautes[0].endswith("Excluding")

        if comparaison_bornes > 0 or (
            comparaison_bornes == 0
            and (borne_basse_exclusive or borne_haute_exclusive)
        ):
            examen["raison"] = "Plage de versions contradictoire"
            return None
            
    for nom, sens, inclusif in bornes:
        if nom not in critere:
            continue

        borne = critere[nom]

        if not isinstance(borne, str) or not borne:
            examen["raison"] = f"Borne invalide : {nom}"
            return None

        comparaison = _comparer_versions(version_installee, borne)

        if comparaison is None:
            examen["raison"] = "Version installée ou borne non comparable"
            return None

        if sens == "min":
            hors_plage = comparaison < 0 or (
                comparaison == 0 and not inclusif
            )
        else:
            hors_plage = comparaison > 0 or (
                comparaison == 0 and not inclusif
            )

        if hors_plage:
            examen["resultat"] = "non_correspondance"
            examen["raison"] = f"Version hors plage ({nom})"
            return False

    examen["resultat"] = "correspondance"
    examen["raison"] = "CPE et version compatibles"
    return True


def _combiner(valeurs: list[bool | None], operateur: str) -> bool | None:
    """Logique AND/OR à trois états."""
    if not valeurs:
        return None

    if operateur == "AND":
        if False in valeurs:
            return False
        if all(valeur is True for valeur in valeurs):
            return True
        return None

    if operateur == "OR":
        if True in valeurs:
            return True
        if all(valeur is False for valeur in valeurs):
            return False
        return None

    return None


def _evaluer_noeud(
    noeud: Any,
    cpe_cible: str,
    version_installee: str,
    criteres_examines: list[dict],
) -> bool | None:
    if not isinstance(noeud, dict):
        return None

    if "operator" not in noeud:
        return None

    operateur = noeud["operator"]

    if not isinstance(operateur, str) or operateur not in {"AND", "OR"}:
        return None

    negate = noeud.get("negate", False)

    if not isinstance(negate, bool):
        return None

    valeurs = []

    cpe_matches = noeud.get("cpeMatch", [])
    noeuds_enfants = noeud.get("nodes", [])

    if not isinstance(cpe_matches, list) or not isinstance(noeuds_enfants, list):
        return None

    for critere in cpe_matches:
        valeurs.append(
            _evaluer_critere(
                cpe_cible,
                version_installee,
                critere,
                criteres_examines,
            )
        )

    for enfant in noeuds_enfants:
        valeurs.append(
            _evaluer_noeud(
                enfant,
                cpe_cible,
                version_installee,
                criteres_examines,
            )
        )

    resultat = _combiner(valeurs, operateur)

    if negate and resultat is not None:
        resultat = not resultat

    return resultat


def evaluer_applicabilite_nvd(
    cpe_cible: str,
    version_installee: str,
    configurations: list[dict],
) -> dict:
    """
    Évalue les configurations CPE NVD pour un logiciel et sa version.

    Ne confirme jamais directement une vulnérabilité.
    """
    if _analyser_cpe(cpe_cible) is None:
        return _resultat(
            "indeterminee", [], "CPE cible invalide ou incomplet"
        )

    if not isinstance(configurations, list) or not configurations:
        return _resultat(
            "indeterminee", [], "Configurations NVD absentes ou invalides"
        )

    criteres_examines = []
    resultats_configurations = []

    for configuration in configurations:
        if not isinstance(configuration, dict):
            return _resultat(
                "indeterminee",
                criteres_examines,
                "Configuration NVD mal formée",
            )

        noeuds = configuration.get("nodes")

        if not isinstance(noeuds, list) or not noeuds:
            return _resultat(
                "indeterminee",
                criteres_examines,
                "Nœuds NVD absents ou invalides",
            )

        operateur = configuration.get("operator", "OR")

        if not isinstance(operateur, str) or operateur not in {"AND", "OR"}:
            return _resultat(
                "indeterminee",
                criteres_examines,
                "Opérateur de configuration inconnu",
            )

        valeurs = [
            _evaluer_noeud(
                noeud,
                cpe_cible,
                version_installee,
                criteres_examines,
            )
            for noeud in noeuds
        ]

        resultat = _combiner(valeurs, operateur)

        negate = configuration.get("negate", False)

        if not isinstance(negate, bool):
            return _resultat(
                "indeterminee",
                criteres_examines,
                "Négation de configuration invalide",
            )

        if negate and resultat is not None:
            resultat = not resultat

        resultats_configurations.append(resultat)

    # Les configurations NVD sont alternatives : OR entre configurations.
    resultat_global = _combiner(resultats_configurations, "OR")

    if resultat_global is True:
        return _resultat(
            "correspondance",
            criteres_examines,
            "Au moins une configuration correspond",
        )

    if resultat_global is False:
        return _resultat(
            "non_correspondance",
            criteres_examines,
            "Aucune configuration ne correspond",
        )

    return _resultat(
        "indeterminee",
        criteres_examines,
        "Les informations disponibles ne permettent pas de conclure",
    )
