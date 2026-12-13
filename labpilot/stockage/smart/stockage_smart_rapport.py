"""Validation et projection d'un rapport smartctl ATA 7.5 en données internes."""

import json
import re
from dataclasses import dataclass
from enum import IntFlag, StrEnum

from labpilot.stockage import stockage_processus
from labpilot.commun.json_strict import lire_flottant_fini, refuser_constante


class CodeSmart(StrEnum):
    RAPPORT = "rapport"
    RAPPORT_PARTIEL = "rapport_partiel"
    VEILLE = "veille"
    ENERGIE_NON_VERIFIABLE = "energie_non_verifiable"
    HOTE_VIRTUALISE = "hote_virtualise"
    HOTE_INDETERMINE = "hote_indetermine"
    IDENTITE_INVALIDE = "identite_invalide"
    IDENTITE_MODIFIEE = "identite_modifiee"
    VERSION_INCOMPATIBLE = "version_incompatible"
    STRUCTURE_INVALIDE = "structure_invalide"
    RETOUR_INCOHERENT = "retour_incoherent"
    SMART_INDISPONIBLE = "smart_indisponible"
    OUTIL_ABSENT = "outil_absent"
    PERMISSIONS_INSUFFISANTES = "permissions_insuffisantes"
    DELAI_DEPASSE = "delai_depasse"
    SORTIE_TROP_GRANDE = "sortie_trop_grande"
    ECHEC_COMMANDE = "echec_commande"
    BUDGET_EPUISE = "budget_epuise"
    IDENTITE_FINALE_INCOMPLETE = "identite_finale_incomplete"
    COLLECTE_EN_COURS = "collecte_smart_en_cours"
    PROCESSUS_RESIDUEL = "processus_smart_residuel"


class BitsSmart(IntFlag):
    ARGUMENTS = 1
    OUVERTURE_IDENTIFICATION = 2
    COMMANDE_OU_SOMME_CONTROLE = 4
    VERDICT_DEFAVORABLE = 8
    ATTRIBUT_PREPANNE = 16
    ATTRIBUT_MARGINAL = 32
    JOURNAL_ERREURS = 64
    JOURNAL_AUTOTESTS = 128


class OrigineVerdictAta(StrEnum):
    DIRECT = "direct"
    ATTRIBUTS = "attributs"
    INDETERMINEE = "indeterminee"


class SeuilsAta(StrEnum):
    INDETERMINES = "indetermines"
    INCOHERENTS = "incoherents"
    AUCUN_FRANCHISSEMENT = "aucun_franchissement"
    HISTORIQUE_SEUL = "historique_seul"
    FRANCHISSEMENT_ACTUEL = "franchissement_actuel"
    PREPANNE_ACTUELLE = "prepanne_actuelle"


@dataclass(frozen=True)
class LectureSmart:
    code: CodeSmart
    bits: BitsSmart | None = None
    verdict_rapporte: bool | None = None
    temperature_celsius: int | None = None
    heures_fonctionnement: int | None = None
    cycles_alimentation: int | None = None
    origine_verdict: OrigineVerdictAta | None = None
    seuils: tuple[SeuilsAta, ...] = (SeuilsAta.INDETERMINES,)


_VEILLE = {0: "STANDBY", 1: "STANDBY_Y"}
_ENERGIE_ACTIVE = {0x80: "IDLE", 0x81: "IDLE_A", 0x82: "IDLE_B", 0x83: "IDLE_C",
                   0x41: "ACTIVE_NV_UP", 0xff: "ACTIVE or IDLE"}
_CONTROLE_INDISPONIBLE = re.compile(
    r"CHECK POWER MODE (?:not implemented|returned unknown value 0x[0-9a-f]{2}), exit\(5\)"
)
_CHAMPS_LECTURE = frozenset({
    "smart_status", "smart_support", "temperature", "power_on_time", "power_cycle_count", "ata_smart_attributes",
})
_VERDICT_DERIVE = "Warning: This result is based on an Attribute check."


def _format_version(valeur, attendue):
    return type(valeur) is list and all(type(chiffre) is int for chiffre in valeur) and valeur == attendue


def _enveloppe(stdout, retour, arguments):
    try:
        doc = json.loads(
            stdout.decode("utf-8"), object_pairs_hook=stockage_processus._objet_json,
            parse_constant=refuser_constante, parse_float=lire_flottant_fini,
        )
    except (ValueError, RecursionError):
        return None, None, CodeSmart.STRUCTURE_INVALIDE
    if type(doc) is not dict or type(doc.get("smartctl")) is not dict:
        return None, None, CodeSmart.STRUCTURE_INVALIDE
    infos = doc["smartctl"]
    if (
        not _format_version(doc.get("json_format_version"), [1, 0])
        or not _format_version(infos.get("version"), [7, 5])
        or infos.get("pre_release") is not False
    ):
        return None, None, CodeSmart.VERSION_INCOMPATIBLE
    if (
        type(retour) is not int or not 0 <= retour <= 255
        or type(infos.get("exit_status")) is not int or infos["exit_status"] != retour
        or infos.get("argv") != ["smartctl", *arguments]
    ):
        return None, None, CodeSmart.RETOUR_INCOHERENT
    return doc, infos, None


def verifier_version(stdout, retour, arguments):
    if retour != 0:
        return CodeSmart.VERSION_INCOMPATIBLE
    doc, _, erreur = _enveloppe(stdout, retour, arguments)
    if erreur:
        return erreur
    if doc.keys() & (_CHAMPS_LECTURE | {"device", "power_mode"}):
        return CodeSmart.RETOUR_INCOHERENT
    return None


def _messages(infos):
    """None indique une enveloppe malformée, distincte d'une liste absente ou vide."""
    valeur = infos.get("messages", [])
    if type(valeur) is not list or len(valeur) > 128:
        return None
    messages = []
    for entree in valeur:
        if type(entree) is not dict or entree.keys() != {"string", "severity"}:
            return None
        texte, severite = entree["string"], entree["severity"]
        if type(texte) is not str or not 1 <= len(texte) <= 512 or not texte.isprintable():
            return None
        if type(severite) is not str or severite not in {"information", "warning", "error"}:
            return None
        messages.append((severite, texte))
    return messages


def _origine_verdict(messages):
    if messages is None:
        return OrigineVerdictAta.INDETERMINEE
    if any(texte == _VERDICT_DERIVE and severite != "warning" for severite, texte in messages):
        return OrigineVerdictAta.INDETERMINEE
    # ATA 7.5, -H : les deux verdicts de repli appellent jwrn, que -j conserve
    # et que noserial ne supprime pas. La commande fixe ne lit pas le statut SCT.
    if ("warning", _VERDICT_DERIVE) in messages:
        return OrigineVerdictAta.ATTRIBUTS
    return OrigineVerdictAta.DIRECT


def masque_sante_coherent(bits, verdict, origine):
    """Vérifie les combinaisons émises par le chemin -H ATA de smartctl 7.5."""
    defavorable = bool(bits & BitsSmart.VERDICT_DEFAVORABLE)
    prepanne = bool(bits & BitsSmart.ATTRIBUT_PREPANNE)
    marginal = bool(bits & BitsSmart.ATTRIBUT_MARGINAL)
    if type(verdict) is bool and defavorable == verdict:
        return False
    if (prepanne and not defavorable) or (defavorable and marginal):
        return False
    # Avec un verdict défavorable dérivé, le repli a trouvé une pré-panne actuelle.
    return not (origine == OrigineVerdictAta.ATTRIBUTS and defavorable and not prepanne)


def _mode_energie(doc, valeurs):
    mode = doc.get("power_mode")
    return (type(mode) is dict and type(mode.get("ata_value")) is int
            and mode["ata_value"] in valeurs and mode.get("name") == valeurs[mode["ata_value"]])


def _entier(valeur, minimum, maximum):
    return valeur if type(valeur) is int and minimum <= valeur <= maximum else None


def _champ(doc, groupe, cle):
    objet = doc.get(groupe)
    return objet.get(cle) if type(objet) is dict else None


def _seuil_attribut(ligne):
    if "thresh" not in ligne and "when_failed" not in ligne:
        return SeuilsAta.INDETERMINES
    valeur = _entier(ligne.get("value"), 0, 255)
    seuil = _entier(ligne.get("thresh"), 0, 255)
    etat = ligne.get("when_failed")
    if valeur is None or seuil is None or type(etat) is not str or etat not in {"", "now", "past"}:
        return SeuilsAta.INCOHERENTS
    if (etat == "now") != (seuil > 0 and valeur <= seuil):
        return SeuilsAta.INCOHERENTS
    if etat == "now":
        prepanne = _champ(ligne, "flags", "prefailure")
        if type(prepanne) is not bool:
            return SeuilsAta.INCOHERENTS
        return SeuilsAta.PREPANNE_ACTUELLE if prepanne else SeuilsAta.FRANCHISSEMENT_ACTUEL

    if seuil == 0:
        return SeuilsAta.INCOHERENTS if etat == "past" else SeuilsAta.AUCUN_FRANCHISSEMENT
    pire = _entier(ligne.get("worst"), 0, 255)
    if pire is None:
        return SeuilsAta.INDETERMINES
    historique = pire <= seuil
    if (etat == "past") != historique:
        return SeuilsAta.INCOHERENTS
    return SeuilsAta.HISTORIQUE_SEUL if historique else SeuilsAta.AUCUN_FRANCHISSEMENT


def _resumer_seuils(doc):
    attributs_ata = doc.get("ata_smart_attributes", {})
    if type(attributs_ata) is not dict:
        return (SeuilsAta.INCOHERENTS,)
    if "table" not in attributs_ata:
        return (SeuilsAta.INDETERMINES,)
    table = attributs_ata["table"]
    if type(table) is not list or len(table) > 30:
        return (SeuilsAta.INCOHERENTS,)
    preuves = set()
    attributs = set()
    for ligne in table:
        numero = _entier(ligne.get("id"), 1, 255) if type(ligne) is dict else None
        if numero is None or numero in attributs:
            return (SeuilsAta.INCOHERENTS,)
        attributs.add(numero)
        preuves.add(_seuil_attribut(ligne))
    return tuple(sorted(preuves)) if preuves else (SeuilsAta.INDETERMINES,)


def interpreter_rapport(stdout, retour, arguments):
    if type(retour) is int and retour < 0:
        return LectureSmart(CodeSmart.ECHEC_COMMANDE)
    doc, infos, erreur = _enveloppe(stdout, retour, arguments)
    if erreur:
        return LectureSmart(erreur)
    messages = _messages(infos)
    disque_ata = (_champ(doc, "device", "protocol") == "ATA" and _champ(doc, "device", "type") == "ata"
                  and _champ(doc, "device", "name") == arguments[-1])
    if retour in (3, 5):
        if doc.keys() & _CHAMPS_LECTURE:
            return LectureSmart(CodeSmart.RETOUR_INCOHERENT)
        if "device" in doc and not disque_ata:
            return LectureSmart(CodeSmart.RETOUR_INCOHERENT)
        if retour == 3:
            code = CodeSmart.VEILLE if disque_ata and _mode_energie(doc, _VEILLE) else CodeSmart.ENERGIE_NON_VERIFIABLE
        else:
            code = (CodeSmart.ENERGIE_NON_VERIFIABLE if disque_ata and "power_mode" not in doc and any(
                severite == "information" and _CONTROLE_INDISPONIBLE.fullmatch(message)
                for severite, message in messages or ()
            ) else CodeSmart.RETOUR_INCOHERENT)
        return LectureSmart(code)

    bits = BitsSmart(retour)
    if bits & BitsSmart.ARGUMENTS:
        code = CodeSmart.ECHEC_COMMANDE if bits == BitsSmart.ARGUMENTS else CodeSmart.RETOUR_INCOHERENT
        return LectureSmart(code, bits)
    if bits & BitsSmart.OUVERTURE_IDENTIFICATION:
        permissions = any(
            severite == "error" and message.startswith("Smartctl open device:") and message.endswith(
                ("Permission denied", "Operation not permitted")
            ) for severite, message in messages or ()
        )
        return LectureSmart(CodeSmart.PERMISSIONS_INSUFFISANTES if permissions else CodeSmart.SMART_INDISPONIBLE, bits)

    if not disque_ata:
        return LectureSmart(CodeSmart.RETOUR_INCOHERENT, bits)
    if not _mode_energie(doc, _ENERGIE_ACTIVE):
        return LectureSmart(CodeSmart.ENERGIE_NON_VERIFIABLE, bits)
    if bits & BitsSmart.COMMANDE_OU_SOMME_CONTROLE:
        # Le masque ne permet pas d'attribuer une erreur de commande ou de checksum à un champ précis.
        return LectureSmart(CodeSmart.SMART_INDISPONIBLE, bits)

    verdict = _champ(doc, "smart_status", "passed")
    verdict = verdict if type(verdict) is bool else None
    temperature = _entier(_champ(doc, "temperature", "current"), -273, 1000)
    heures = _entier(_champ(doc, "power_on_time", "hours"), 0, 2**64 - 1)
    cycles = _entier(doc.get("power_cycle_count"), 0, 2**64 - 1)
    mesures_exploitables = any(valeur is not None for valeur in (temperature, heures, cycles))
    support = doc.get("smart_support", {})
    if type(support) is not dict or any(type(support[cle]) is not bool for cle in ("available", "enabled") if cle in support):
        return LectureSmart(CodeSmart.STRUCTURE_INVALIDE, bits)
    indisponible = support.get("available") is False or support.get("enabled") is False
    if indisponible:
        incoherent = verdict is not None or mesures_exploitables or (
            support.get("available") is False and support.get("enabled") is True
        )
        code = CodeSmart.RETOUR_INCOHERENT if incoherent else CodeSmart.SMART_INDISPONIBLE
        return LectureSmart(code, bits)

    origine = _origine_verdict(messages) if verdict is not None else None
    if not masque_sante_coherent(bits, verdict, origine):
        return LectureSmart(CodeSmart.RETOUR_INCOHERENT, bits, None, temperature, heures, cycles)
    if verdict is None and not mesures_exploitables:
        return LectureSmart(CodeSmart.SMART_INDISPONIBLE, bits)
    code = CodeSmart.RAPPORT if verdict is not None and None not in (temperature, heures, cycles) else CodeSmart.RAPPORT_PARTIEL
    return LectureSmart(code, bits, verdict, temperature, heures, cycles, origine, _resumer_seuils(doc))
