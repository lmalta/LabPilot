"""Validation et projection JSON des résultats de stockage normalisés."""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType
from typing import Literal

from labpilot.stockage.smart import stockage_smart_contrats as contrat_smart


StatutCollecte = Literal["complete", "partielle", "indisponible"]
EtatInformation = Literal["connu", "inconnu", "indisponible", "non_applicable", "non_demande"]
ETATS_INFORMATION = frozenset({"connu", "inconnu", "indisponible", "non_applicable", "non_demande"})
CAPACITE_MAX = 2**128 - 1
_ENTIER_JSON_MAX = 2**53 - 1
_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_EXCLUS = {"non_applicable", "non_demande"}
_CAPACITES = frozenset({
    "capacite_totale_octets", "capacite_utilisee_octets", "capacite_disponible_octets",
    "capacite_provisionnee_octets", "capacite_physique_octets",
})
_TAUX = {"utilisation_reelle", "provisionnement_logique"}
_CHAMPS = {"sante", "disponibilite", "etat_administratif", "etat_natif", "relations"}
_INODES = ("inodes_totaux", "inodes_utilises", "inodes_disponibles")
_COMPTEURS = {
    *_INODES, "espace_libre_non_disponible_octets", "reservation_octets", "reservation_reference_octets",
    "espace_reference_octets", "espace_logique_utilise_octets", "nombre_erreurs",
}
_QUOTAS = {"quota_octets", "quota_reference_octets"}
_RATIOS = {"ratio_compression_rapporte", "occupation_data_rapportee", "occupation_metadonnees_rapportee"}
_METRIQUES = _COMPTEURS | _QUOTAS | _RATIOS
_DATES = {"debut_utc", "fin_utc", "date_etat_utc"}
_CODES_ATTRIBUTS = {"type_fs", "genre_bloc", "compression", "type_vdev", "classe_vdev", "type_disque"}
_ATTRIBUTS = {"nom", "modele", "amovible", "lecture_seule", "point_montage_local"} | _DATES | _CODES_ATTRIBUTS
_ATTRIBUTS_PROXMOX = {"type_stockage", "partage", "noeuds_autorises", "contenus_autorises"}
_DESTINATION = {"stockage_archive", "type_destination", "destination_partagee", "consultations"}
_ARCHIVE = {
    "noeud_observation", "format_archive", "type_invite", "vmid", "creation_unix", "protegee",
    "chiffree", "verification_pbs", "taille_rapportee_octets", "taille_approximative_octets",
}
_ATTRIBUTS_TACHE = {
    "noeud", "stockage", "planification", "prochaine_execution_unix", "mode", "compression_sauvegarde",
    "retention", "elagage", "selection", "tous", "invites", "exclusions", "pool",
}
_CODE_DESCRIPTIF = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,63}")
_DECIMAL = re.compile(r"[0-9]+(?:\.[0-9]+)?")
_IDENTITE = ("source", "equipement", "type_ressource", "identifiant_natif")
_VISIBILITES = {"cible", "visible_par_compte"}


def _figer_collections(objet, *champs):
    def copie(valeur):
        if isinstance(valeur, Mapping):
            return MappingProxyType({cle: copie(element) for cle, element in valeur.items()})
        if isinstance(valeur, (list, tuple)):
            return tuple(copie(element) for element in valeur)
        if isinstance(valeur, (set, frozenset)):
            return frozenset(valeur)
        return valeur

    for champ in champs:
        object.__setattr__(objet, champ, copie(getattr(objet, champ)))


# True établit l'inapplicabilité, False l'applicabilité, None laisse la question ouverte.
RegleInapplicabilite = Callable[[Mapping[str, str], Mapping[str, bool]], bool | None]


@dataclass(frozen=True)
class FormatIdentifiant:
    motif: str
    minimum: int
    maximum: int
    valide: Callable[[str], bool] | None = None

    def accepte(self, valeur: object) -> bool:
        return (
            type(valeur) is str and self.minimum <= len(valeur) <= self.maximum
            and valeur.isprintable() and re.fullmatch(self.motif, valeur) is not None
            and (self.valide is None or self.valide(valeur))
        )


@dataclass(frozen=True)
class RegleChamp:
    attendu: bool
    etats: frozenset[str]
    methodes: frozenset[str] = frozenset()
    portees: frozenset[str] = frozenset()
    non_applicable: RegleInapplicabilite | None = None

    def __post_init__(self):
        _figer_collections(self, "etats", "methodes", "portees")


@dataclass(frozen=True)
class RegleSection:
    types: frozenset[str]
    methodes: frozenset[str]
    couverture_attendue: bool = True
    non_applicable: RegleInapplicabilite | None = None
    faits_booleens: frozenset[str] = frozenset()

    def __post_init__(self):
        _figer_collections(self, "types", "methodes", "faits_booleens")


@dataclass(frozen=True)
class RegleRelation:
    methodes: Mapping[str, frozenset[str]]
    preuves_confirmation: Mapping[str, frozenset[str]] = field(default_factory=dict)
    exige_resolution: bool = False
    # (source, équipement, état, méthode) -> preuves de confirmation admises.
    provenances_externes: Mapping[tuple[str, str, str, str], frozenset[str]] = field(default_factory=dict)

    # (source, type cible éventuel) -> validateur de la référence non résolue.
    references_natives: Mapping[tuple[str, str | None], FormatIdentifiant] = field(default_factory=dict)

    def __post_init__(self):
        _figer_collections(self, "methodes", "preuves_confirmation", "provenances_externes", "references_natives")


@dataclass(frozen=True)
class RegleTaux:
    methode: str
    denominateur: str
    # Chaque opérande est décrit par (méthode de mesure, portée, nature).
    numerateur: tuple[str, str, str]
    reference: tuple[str, str, str]
    # Une référence distincte exige aussi un lien confirmé de ce type.
    relation_reference: str | None = None

    def __post_init__(self):
        _figer_collections(self, "numerateur", "reference")


@dataclass(frozen=True)
class ProfilRessource:
    identifiant: FormatIdentifiant
    champs: Mapping[str, RegleChamp]
    etats_natifs: frozenset[str] = frozenset()
    relations: Mapping[str, RegleRelation] = field(default_factory=dict)
    taux: Mapping[str, tuple[RegleTaux, ...]] = field(default_factory=dict)
    faits_booleens: frozenset[str] = frozenset()
    metriques: Mapping[str, RegleChamp] = field(default_factory=dict)
    attributs: Mapping[str, RegleChamp] = field(default_factory=dict)
    smart: contrat_smart.ProfilSmart | None = None

    def __post_init__(self):
        _figer_collections(self, "champs", "etats_natifs", "relations", "taux", "faits_booleens", "metriques", "attributs")
        _exiger(self.metriques.keys() <= _METRIQUES
                and self.attributs.keys() <= _ATTRIBUTS | _ATTRIBUTS_PROXMOX | _ATTRIBUTS_TACHE | _DESTINATION | _ARCHIVE,
                "Extension hors du profil de stockage.")


@dataclass(frozen=True)
class RegleDiagnostic:
    niveau: Literal["information", "limitation", "erreur"]
    degrade: bool
    cibles: frozenset[str] = frozenset({"section"})

    def __post_init__(self):
        _figer_collections(self, "cibles")


@dataclass(frozen=True)
class ProfilCollecte:
    source: str
    sections: Mapping[str, RegleSection]
    types: Mapping[str, ProfilRessource]
    methodes: frozenset[str]
    portees: frozenset[str]
    equipement: FormatIdentifiant
    reference_native: FormatIdentifiant
    observation: FormatIdentifiant
    diagnostics: Mapping[str, RegleDiagnostic] = field(default_factory=dict)
    # Les cibles externes sont décrites par des formats, indépendamment des collecteurs.
    cibles_externes: Mapping[str, tuple[FormatIdentifiant, Mapping[str, FormatIdentifiant]]] = field(
        default_factory=dict
    )

    def __post_init__(self):
        _figer_collections(self, "sections", "types", "methodes", "portees", "diagnostics", "cibles_externes")
        _exiger(all(type_.smart is None or (nom == "bloc" and type(type_.smart) is contrat_smart.ProfilSmart)
                    for nom, type_ in self.types.items()), "Profil SMART réservé aux blocs.")
        for nom, type_ in self.types.items():
            if type_.attributs.keys() & _DESTINATION:
                _exiger(self.source == "proxmox" and nom == "destination_sauvegarde_proxmox")
            if type_.attributs.keys() & _ARCHIVE:
                _exiger(self.source == "proxmox" and nom == "sauvegarde_proxmox")
            if type_.attributs.keys() & _ATTRIBUTS_TACHE:
                _exiger(self.source == "proxmox" and nom == "tache_sauvegarde_proxmox",
                        "Attributs réservés aux tâches de sauvegarde Proxmox.")
            if type_.attributs.keys() & _ATTRIBUTS_PROXMOX:
                _exiger(self.source == "proxmox" and nom == "stockage_proxmox",
                        "Attributs réservés au stockage Proxmox.")


_OBSERVATION_SMART = FormatIdentifiant(r"smart-[1-9][0-9]{0,15}", 7, 22)
_DIAGNOSTICS = {
    **{f"smart_{motif}": RegleDiagnostic("limitation", True) for motif in contrat_smart._MOTIFS},
    "lignes_rejetees": RegleDiagnostic("limitation", True),
    "couverture_limitee": RegleDiagnostic("limitation", True),
    "couverture_non_etablie": RegleDiagnostic("limitation", True),
    "couverture_non_exigee": RegleDiagnostic("information", False),
    "information_indisponible": RegleDiagnostic("erreur", False, frozenset({"champ"})),
    "taux_indetermine": RegleDiagnostic("information", False, frozenset({"champ"})),
    "taux_incompatible": RegleDiagnostic("limitation", False, frozenset({"champ"})),
    "taux_hors_limites": RegleDiagnostic("limitation", False, frozenset({"champ"})),
    "relation_non_resolue": RegleDiagnostic("limitation", True, frozenset({"champ"})),
}


def _exiger(condition, message="Structure de stockage invalide."):
    if not condition:
        raise ValueError(message)


def _objet(valeur, requis, facultatifs=()):
    _exiger(type(valeur) is dict and set(requis) <= valeur.keys() <= set(requis) | set(facultatifs))
    return valeur


def _choix(valeur, choix):
    _exiger(type(valeur) is str and valeur in choix, "Code de stockage invalide.")
    return valeur


def _code(valeur):
    _exiger(type(valeur) is str and _CODE.fullmatch(valeur), "Code de stockage invalide.")
    return valeur


def _identifiant(valeur, format_identifiant):
    _exiger(format_identifiant.accepte(valeur), "Identifiant de stockage invalide.")
    return valeur


def _entier(valeur, maximum, minimum=0):
    _exiger(type(valeur) is int and minimum <= valeur <= maximum, "Entier de stockage hors limites.")
    return valeur


def _liste(valeur):
    _exiger(type(valeur) is list, "Liste de stockage invalide.")
    return valeur


def _formats(profil, source):
    _choix(source, {profil.source, *profil.cibles_externes})
    if source == profil.source:
        return profil.equipement, {nom: type_.identifiant for nom, type_ in profil.types.items()}
    return profil.cibles_externes[source]


def _identite(donnee, profil):
    _objet(donnee, _IDENTITE)
    source = _code(donnee["source"])
    equipement, types = _formats(profil, source)
    type_ = _choix(donnee["type_ressource"], types)
    return {
        "source": source,
        "equipement": _identifiant(donnee["equipement"], equipement),
        "type_ressource": type_,
        "identifiant_natif": _identifiant(donnee["identifiant_natif"], types[type_]),
    }


def _cle_identite(identite):
    return tuple(identite[champ] for champ in _IDENTITE)


def _perimetre_mesure(donnee, profil, portees):
    _objet(donnee, {"ressource", "portee", "nature"})
    return {
        "ressource": _identite(donnee["ressource"], profil),
        "portee": _choix(donnee["portee"], portees),
        "nature": _choix(donnee["nature"], {"logique", "physique"}),
    }


def _provenance(donnee, profil, perimetre, methodes, *, portees=None, facultatifs=()):
    requis = {"source", "equipement", "methode"}
    if portees is not None:
        requis.add("perimetre_mesure")
    _objet(donnee, requis, facultatifs)
    _exiger(all(donnee[champ] == perimetre[champ] for champ in ("source", "equipement")),
            "Provenance de stockage incohérente.")
    resultat = {
        "source": perimetre["source"], "equipement": perimetre["equipement"],
        "methode": _choix(donnee["methode"], methodes),
    }
    if portees is not None:
        resultat["perimetre_mesure"] = _perimetre_mesure(donnee["perimetre_mesure"], profil, portees)
    return resultat


def _provenance_relation(donnee, etat, regle, profil, perimetre, section):
    confirmation = etat == "confirmee"
    facultatifs = {"preuve"} if confirmation else ()
    _objet(donnee, {"source", "equipement", "methode"}, facultatifs)
    if all(donnee[champ] == perimetre[champ] for champ in ("source", "equipement")):
        resultat = _provenance(
            donnee, profil, perimetre,
            section.methodes & profil.methodes & regle.methodes.get(etat, frozenset()),
            facultatifs=facultatifs,
        )
        preuves = regle.preuves_confirmation.get(resultat["methode"], frozenset())
    else:
        source = _code(donnee["source"])
        format_equipement, _ = _formats(profil, source)
        equipement = _identifiant(donnee["equipement"], format_equipement)
        methode = _code(donnee["methode"])
        cle = (source, equipement, etat, methode)
        _exiger(cle in regle.provenances_externes, "Provenance externe de relation non autorisée.")
        preuves = regle.provenances_externes[cle]
        resultat = {"source": source, "equipement": equipement, "methode": methode}
    if confirmation:
        resultat["preuve"] = _choix(donnee.get("preuve"), preuves)
    return resultat


def _relations(donnees, profil, type_, perimetre, section):
    liens = {}
    for donnee in _liste(donnees):
        _objet(donnee, {"type", "cible", "etat", "provenance"})
        nom = _choix(donnee["type"], type_.relations)
        regle = type_.relations[nom]
        etat = _choix(donnee["etat"], {"declaree", "confirmee", "non_resolue"})
        provenance = _provenance_relation(donnee["provenance"], etat, regle, profil, perimetre, section)
        if etat == "non_resolue":
            cible_brute = _objet(donnee["cible"], {"reference_native"}, _IDENTITE[:-1])
            source = _code(cible_brute.get("source", profil.source))
            equipement, types = _formats(profil, source)
            type_cible = cible_brute.get("type_ressource")
            if "type_ressource" in cible_brute:
                _choix(type_cible, types)
            reference = cible_brute["reference_native"]
            format_reference = profil.reference_native
            if regle.references_natives:
                cle_format = (source, type_cible)
                _exiger(cle_format in regle.references_natives, "Type de référence de stockage invalide.")
                format_reference = regle.references_natives[cle_format]
            cible = {"reference_native": _identifiant(reference, format_reference)}
            if "source" in cible_brute:
                cible["source"] = source
            if "equipement" in cible_brute:
                cible["equipement"] = _identifiant(cible_brute["equipement"], equipement)
            if "type_ressource" in cible_brute:
                cible["type_ressource"] = type_cible
            cle = (nom, "partielle", tuple(cible.get(champ, "") for champ in _IDENTITE[:-1]), cible["reference_native"])
        else:
            cible = _identite(donnee["cible"], profil)
            _exiger(not regle.references_natives or (cible["source"], cible["type_ressource"]) in regle.references_natives,
                    "Type de référence de stockage invalide.")
            cle = (nom, "complete", _cle_identite(cible))
        _exiger(cle not in liens, "Relation de stockage dupliquée ou contradictoire.")
        liens[cle] = {"type": nom, "cible": cible, "etat": etat, "provenance": provenance}
    return [liens[cle] for cle in sorted(liens)]


def _faits(donnee, autorises):
    _objet(donnee, (), autorises)
    _exiger(all(type(valeur) is bool for valeur in donnee.values()), "Fait de stockage invalide.")
    return MappingProxyType(dict(donnee))


def _valider_applicabilite(etat, regle, contexte, faits):
    non_applicable = False if regle is None else regle(MappingProxyType(contexte), faits)
    if non_applicable is None:
        coherent = etat in {"inconnu", "indisponible"}
    else:
        coherent = type(non_applicable) is bool and (etat == "non_applicable") == non_applicable
    _exiger(coherent, "Applicabilité de stockage incohérente.")


def _valeur_metrique(nom, valeur):
    if nom in _COMPTEURS:
        return str(_entier(valeur, CAPACITE_MAX))
    if nom in _QUOTAS:
        _objet(valeur, {"mode"}, {"octets"})
        mode = _choix(valeur["mode"], {"borne", "illimite"})
        if mode == "illimite":
            _objet(valeur, {"mode"})
            return {"mode": mode}
        _objet(valeur, {"mode", "octets"})
        return {"mode": mode, "octets": str(_entier(valeur["octets"], CAPACITE_MAX))}

    # La chaîne contient un facteur de compression ou un pourcentage natif.
    _exiger(type(valeur) is str and len(valeur) <= 64 and _DECIMAL.fullmatch(valeur),
            "Ratio de stockage invalide.")
    entier, _, fraction = valeur.partition(".")
    numerateur = int(entier + fraction)
    denominateur = 10 ** len(fraction)
    compression = nom == "ratio_compression_rapporte"
    if not compression:
        _exiger(numerateur <= 100 * denominateur, "Ratio de stockage hors limites.")
    quotient, reste = divmod(numerateur * (10000 if compression else 100), denominateur)
    return _entier(quotient + (2 * reste >= denominateur),
                   _ENTIER_JSON_MAX if compression else 10000, 1 if compression else 0)


def _valeur_attribut(nom, valeur, identite, faits):
    if nom in _DESTINATION or nom in _ARCHIVE:
        from .proxmox.archives import valider_attribut

        return valider_attribut(nom, valeur)
    if nom in _ATTRIBUTS_TACHE:
        from .proxmox.sauvegardes import valider_attribut

        return valider_attribut(nom, valeur)
    if nom in _ATTRIBUTS_PROXMOX:
        from .proxmox.validation import valider_attribut

        return valider_attribut(nom, valeur)
    if nom in {"amovible", "lecture_seule"}:
        _exiger(type(valeur) is bool, "Attribut booléen de stockage invalide.")
    elif nom in _DATES:
        _exiger(type(valeur) is str and re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z", valeur
        ), "Horodatage UTC invalide.")
        try:
            datetime.fromisoformat(valeur)
        except ValueError:
            raise ValueError("Horodatage UTC invalide.") from None
    elif nom in _CODES_ATTRIBUTS:
        _exiger(type(valeur) is str and _CODE_DESCRIPTIF.fullmatch(valeur), "Code descriptif de stockage invalide.")
    elif nom == "point_montage_local":
        _exiger(
            identite["type_ressource"] == "montage" and faits.get("montage_local") is True
            and type(valeur) is str and valeur.startswith("/") and valeur.isprintable()
            and len(valeur.encode("utf-8")) <= 4096
            and not {".", ".."}.intersection(valeur.split("/")) and "//" not in valeur,
            "Point de montage local invalide.",
        )
    else:
        _exiger(type(valeur) is str and 1 <= len(valeur) <= 128 and valeur.isprintable() and valeur.strip()
                and not valeur.lstrip().startswith("/") and ":/" not in valeur and "\\" not in valeur,
                "Libellé descriptif de stockage invalide.")
    return valeur


def _information(donnee, nom, regle, demandee, profil, type_, perimetre, section, identite, faits):
    facultatifs = {"provenance", "completude"} if nom == "relations" else {"provenance"}
    _objet(donnee, {"etat", "valeur"}, facultatifs)
    etat = _choix(donnee["etat"], ETATS_INFORMATION & regle.etats)
    _exiger((etat == "non_demande") == (not demandee), "État incompatible avec la demande de stockage.")
    if demandee:
        _valider_applicabilite(etat, regle.non_applicable, identite, faits)
    info = {"etat": etat, "valeur": None}
    valeur = donnee["valeur"]
    if "completude" in donnee:
        _exiger(etat == "connu" and type(valeur) is list and bool(valeur),
                "Une collection de relations partielle exige des relations connues.")
        info["completude"] = _choix(donnee["completude"], {"partielle"})
    if etat != "connu":
        _exiger(valeur is None and (etat not in _EXCLUS or "provenance" not in donnee))
    else:
        _exiger("provenance" in donnee, "Une valeur connue exige une provenance de stockage.")
    methodes = section.methodes & regle.methodes & profil.methodes
    portees = regle.portees & profil.portees
    groupe, _, cle = nom.partition(".")
    if "provenance" in donnee:
        mesure_directe = nom in _CAPACITES or groupe == "metriques"
        mesure = etat == "connu" and (mesure_directe or nom in _TAUX)
        info["provenance"] = _provenance(
            donnee["provenance"], profil, perimetre, methodes,
            portees=portees if mesure else None,
            facultatifs=({"observation"} if mesure and mesure_directe
                         else {"operandes"} if mesure else ()),
        )
        if mesure and mesure_directe and "observation" in donnee["provenance"]:
            info["provenance"]["observation"] = _identifiant(donnee["provenance"]["observation"], profil.observation)
        if mesure and nom in _TAUX:
            operandes = _objet(donnee["provenance"].get("operandes"), {"numerateur", "denominateur"})
            info["provenance"]["operandes"] = {}
            for role in ("numerateur", "denominateur"):
                operande = _objet(operandes[role], {"champ", "perimetre_mesure"})
                info["provenance"]["operandes"][role] = {
                    "champ": _choix(operande["champ"], _CAPACITES),
                    "perimetre_mesure": _perimetre_mesure(operande["perimetre_mesure"], profil, profil.portees),
                }
    if etat == "connu":
        if groupe == "metriques":
            _exiger(info["provenance"]["perimetre_mesure"]["ressource"] == identite,
                    "Périmètre de la métrique de stockage incohérent.")
            info["valeur"] = _valeur_metrique(cle, valeur)
        elif groupe == "attributs":
            info["valeur"] = _valeur_attribut(cle, valeur, identite, faits)
        elif nom in _CAPACITES:
            info["valeur"] = _entier(valeur, CAPACITE_MAX)
        elif nom in _TAUX:
            # Le candidat ne fournit que la provenance. Le taux sera calculé après l'inventaire.
            _exiger(valeur is None, "Un taux de stockage doit être calculé.")
        elif nom == "relations":
            info["valeur"] = _relations(valeur, profil, type_, perimetre, section)
        else:
            choix = {
                "sante": {"sain", "degrade", "critique", "hors_ligne"},
                "disponibilite": {"accessible", "inaccessible"},
                "etat_administratif": {"active", "desactive", "maintenance"},
                "etat_natif": type_.etats_natifs,
            }
            info["valeur"] = _choix(valeur, choix[nom])
    return info


def _valider_inodes(metriques):
    observations = {}
    for nom in _INODES:
        info = metriques.get(nom)
        if info is not None and info["etat"] == "connu":
            provenance = info["provenance"]
            _exiger("observation" in provenance, "Un compteur d’inodes connu exige un identifiant d’observation.")
            mesure = provenance["perimetre_mesure"]
            cle = (provenance["observation"], _cle_identite(mesure["ressource"]), mesure["portee"], mesure["nature"])
            observations.setdefault(cle, {})[nom] = int(info["valeur"])
    for compteurs in observations.values():
        total, utilises, disponibles = _INODES
        if total in compteurs:
            _exiger(compteurs.get(utilises, 0) + compteurs.get(disponibles, 0) <= compteurs[total],
                    "Compteurs d’inodes incohérents.")


def _regles_champs(type_):
    yield from type_.champs.items()
    for groupe in ("metriques", "attributs"):
        for nom, regle in getattr(type_, groupe).items():
            yield f"{groupe}.{nom}", regle


def _provenance_smart(donnee, methode, profil, perimetre, section, identite):
    resultat = _provenance(
        donnee, profil, perimetre, {methode} & profil.methodes & section.methodes,
        portees={contrat_smart._PORTEE} & profil.portees, facultatifs={"observation"},
    )
    mesure = resultat["perimetre_mesure"]
    _exiger(mesure["ressource"] == identite and mesure["nature"] == "physique",
            "Périmètre de mesure SMART incohérent.")
    resultat["observation"] = _identifiant(donnee.get("observation"), _OBSERVATION_SMART)
    _identifiant(resultat["observation"], profil.observation)
    return resultat


def _ressource(donnee, profil, perimetre, section, champs_demandes, smart_demande):
    requis = {"identite", "capacites", "occupation", *_CHAMPS}
    facultatifs = {"faits", "smart"} if smart_demande else {"faits"}
    _objet(donnee, requis, facultatifs | {"metriques", "attributs"})
    identite = _identite(donnee["identite"], profil)
    _exiger(
        identite["source"] == profil.source and identite["equipement"] == perimetre["equipement"]
        and identite["type_ressource"] in section.types,
        "Identité hors du périmètre de stockage.",
    )
    type_ = profil.types[identite["type_ressource"]]
    extensions = {groupe for groupe in ("metriques", "attributs") if getattr(type_, groupe)}
    _exiger("smart" not in donnee or type_.smart is not None, "SMART hors du profil de la ressource.")
    _objet(donnee, requis | extensions, facultatifs)
    faits = _faits(donnee.get("faits", {}), type_.faits_booleens)
    capacites = set(type_.champs) & _CAPACITES
    _objet(donnee["capacites"], capacites)
    _objet(donnee["occupation"], _TAUX)
    resultat = {"identite": identite, "capacites": {}, "occupation": {}}
    for nom in sorted(capacites | _TAUX | _CHAMPS):
        regle = type_.champs[nom]
        cible = resultat
        if nom in _CAPACITES:
            cible, brut = resultat["capacites"], donnee["capacites"][nom]
        elif nom in _TAUX:
            cible, brut = resultat["occupation"], donnee["occupation"][nom]
        else:
            brut = donnee[nom]
        cible[nom] = _information(
            brut, nom, regle, regle.attendu or nom in champs_demandes,
            profil, type_, perimetre, section, identite, faits,
        )
    for groupe in sorted(extensions):
        regles = getattr(type_, groupe)
        valeurs = _objet(donnee[groupe], regles)
        resultat[groupe] = {}
        for cle, regle in sorted(regles.items()):
            nom = f"{groupe}.{cle}"
            resultat[groupe][cle] = _information(
                valeurs[cle], nom, regle, regle.attendu or nom in champs_demandes,
                profil, type_, perimetre, section, identite, faits,
            )
    if "metriques" in resultat:
        _valider_inodes(resultat["metriques"])
    if "smart" in donnee:
        resultat["smart"] = contrat_smart.projeter_smart(
            donnee["smart"], type_.smart, ETATS_INFORMATION,
            lambda provenance, methode: _provenance_smart(provenance, methode, profil, perimetre, section, identite),
        )
    return resultat


def _champs(ressource):
    yield from ressource["capacites"].items()
    yield from ressource["occupation"].items()
    for nom in sorted(_CHAMPS):
        yield nom, ressource[nom]
    for groupe in ("metriques", "attributs"):
        for nom, info in ressource.get(groupe, {}).items():
            yield f"{groupe}.{nom}", info


def _signature_mesure(provenance):
    mesure = provenance["perimetre_mesure"]
    return provenance["methode"], mesure["portee"], mesure["nature"]


def _calculer_taux(nom, info, ressource, ressources, regles):
    provenance = info["provenance"]
    references = provenance["operandes"]
    identite = ressource["identite"]
    numerateur = ("capacite_utilisee_octets" if nom == "utilisation_reelle"
                  else "capacite_provisionnee_octets")
    ref_num = references["numerateur"]
    ref_den = references["denominateur"]
    mesure_den = ref_den["perimetre_mesure"]
    if (ref_num["champ"] != numerateur or ref_num["perimetre_mesure"]["ressource"] != identite
            or provenance["perimetre_mesure"] != mesure_den):
        return None, "taux_incompatible"
    cible = mesure_den["ressource"]
    if nom == "utilisation_reelle" and (
        ref_den["champ"] != "capacite_totale_octets" or ref_num["perimetre_mesure"] != mesure_den
    ):
        return None, "taux_incompatible"
    if nom == "provisionnement_logique" and ref_num["perimetre_mesure"]["nature"] != "logique":
        return None, "taux_incompatible"

    regles = [regle for regle in regles
              if regle.methode == provenance["methode"] and regle.denominateur == ref_den["champ"]]
    if not regles:
        return None, "taux_incompatible"
    valeurs = []
    mesures = []
    for reference in (ref_num, ref_den):
        perimetre = reference["perimetre_mesure"]
        origine = ressources.get(_cle_identite(perimetre["ressource"]))
        info_capacite = origine["capacites"].get(reference["champ"]) if origine is not None else None
        if info_capacite is None or info_capacite["etat"] != "connu":
            return None, "taux_indetermine"
        mesure = info_capacite["provenance"]
        if mesure["perimetre_mesure"] != perimetre:
            return None, "taux_incompatible"
        valeurs.append(info_capacite["valeur"])
        mesures.append(mesure)

    liens = ressource["relations"]["valeur"] or []
    compatible = any(
        regle.numerateur == _signature_mesure(mesures[0])
        and regle.reference == _signature_mesure(mesures[1])
        and (cible == identite or (regle.relation_reference is not None and any(
            lien["type"] == regle.relation_reference and lien["etat"] == "confirmee"
            and lien["cible"] == cible for lien in liens
        )))
        for regle in regles
    )
    if (not compatible or "observation" not in mesures[0]
            or mesures[0]["observation"] != mesures[1].get("observation")):
        return None, "taux_incompatible"
    utilisee, total = valeurs
    if total == 0:
        return None, "taux_indetermine"
    if nom == "utilisation_reelle" and utilisee > total:
        return None, "taux_incompatible"
    quotient, reste = divmod(utilisee * 10000, total)
    resultat = quotient + (2 * reste >= total)
    if resultat > _ENTIER_JSON_MAX:
        return None, "taux_hors_limites"
    return resultat, None


def _section(donnee, demandee, profil, perimetre, regle, champs_demandes, smart_demande):
    _objet(donnee, {"etat", "ressources", "nombre_rejets", "couverture"}, {"faits"})
    faits = _faits(donnee.get("faits", {}), regle.faits_booleens)
    etat = _choix(donnee["etat"], ETATS_INFORMATION)
    _exiger((etat == "non_demande") == (not demandee), "Section incompatible avec la demande de stockage.")
    if demandee:
        _valider_applicabilite(etat, regle.non_applicable, perimetre, faits)
    nombre = _entier(donnee["nombre_rejets"], _ENTIER_JSON_MAX)
    couverture = donnee["couverture"]
    ressources = donnee["ressources"]
    if etat in _EXCLUS:
        _exiger(couverture is None and nombre == 0)
    else:
        _choix(couverture, {"complete", "limitee", "inconnue"})
        if perimetre["visibilite_demandee"] == "cible" and perimetre["visibilite"] == "visible_par_compte":
            _exiger(couverture == "limitee", "Couverture de stockage incompatible avec la visibilité.")
    if etat == "connu":
        ressources = [_ressource(r, profil, perimetre, regle, champs_demandes, smart_demande) for r in _liste(ressources)]
        if nombre and not ressources:
            etat, ressources = "indisponible", None
        elif not ressources:
            _exiger(couverture != "inconnue", "Une liste vide exige une couverture établie.")
    else:
        _exiger(ressources is None and (nombre == 0 or etat == "indisponible"))
    return {"etat": etat, "ressources": ressources, "nombre_rejets": nombre, "couverture": couverture}


def _diagnostics(donnees, profil, sections, ressources, derives):
    regles = {**profil.diagnostics, **_DIAGNOSTICS}
    resultat = {}
    for donnee in [*_liste(donnees), *derives]:
        _objet(donnee, {"section", "code"}, {"ressource", "champ", "nombre"})
        nom = _choix(donnee["section"], sections)
        code = _choix(donnee["code"], regles)
        regle = regles[code]
        section = sections[nom]
        _exiger(section["etat"] not in _EXCLUS, "Diagnostic sur une section de stockage exclue.")
        diagnostic = {"section": nom, "code": code, "niveau": regle.niveau}
        cle_ressource = ()
        cible = "section"
        if "ressource" in donnee:
            identite = _identite(donnee["ressource"], profil)
            cle_ressource = _cle_identite(identite)
            _exiger(cle_ressource in ressources and ressources[cle_ressource][0] == nom,
                    "Cible du diagnostic de stockage invalide.")
            diagnostic["ressource"] = identite
            cible = "ressource"
        champ = ""
        if "champ" in donnee:
            _exiger(cible == "ressource")
            infos = dict(_champs(ressources[cle_ressource][1]))
            champ = _choix(donnee["champ"], infos)
            _exiger(infos[champ]["etat"] not in _EXCLUS)
            diagnostic["champ"] = champ
            cible = "champ"
        _exiger(cible in regle.cibles, "Cible du diagnostic de stockage invalide.")
        if code == "lignes_rejetees":
            nombre = _entier(donnee.get("nombre"), _ENTIER_JSON_MAX, 1)
            _exiger(nombre == section["nombre_rejets"], "Compteur de rejets de stockage incohérent.")
            diagnostic["nombre"] = nombre
        else:
            _exiger("nombre" not in donnee)
        if code == "couverture_limitee":
            _exiger(section["couverture"] == "limitee", "Diagnostic de couverture incohérent.")
        cle = (nom, code, cle_ressource, champ)
        _exiger(cle not in resultat, "Diagnostic de stockage dupliqué.")
        resultat[cle] = diagnostic

    for nom, section in sections.items():
        if section["etat"] in _EXCLUS:
            continue
        codes = {cle[1] for cle in resultat if cle[0] == nom and not cle[2]}
        _exiger(("lignes_rejetees" in codes) == (section["nombre_rejets"] > 0),
                "Diagnostic de rejets de stockage manquant.")
        _exiger(section["couverture"] != "limitee" or "couverture_limitee" in codes,
                "Diagnostic de couverture manquant.")
        if section["etat"] == "indisponible":
            _exiger(any(regles[code].niveau == "erreur" or code == "lignes_rejetees" for code in codes),
                    "Diagnostic d’indisponibilité de stockage manquant.")
    degrade = any(regles[item["code"]].degrade for item in resultat.values())
    return [resultat[cle] for cle in sorted(resultat)], degrade


def construire_resultat_stockage(
    profil: ProfilCollecte, perimetre: dict, demande: Mapping[str, frozenset[str]],
    sections: dict, diagnostics: list, *, couverture_smart: dict | None = None,
) -> dict:
    """Construit un résultat JSON à partir d'un profil statique et d'une collecte normalisée.

    La demande associe les sections demandées aux champs facultatifs sélectionnés.
    Les extensions utilisent les noms qualifiés dans la demande et les diagnostics.
    Les ratios rapportés entrent sous forme de décimaux textuels sans unité ajoutée.
    La présence de couverture_smart active la projection SMART pour cet appel.
    Les calculateurs reçoivent une provenance et des références, avec une valeur
    d'entrée nulle. Le constructeur résout ces références avant la projection JSON.
    """
    _objet(perimetre, {"source", "equipement", "portee", "visibilite", "visibilite_demandee"})
    perimetre = {
        "source": _choix(perimetre["source"], {profil.source}),
        "equipement": _identifiant(perimetre["equipement"], profil.equipement),
        "portee": _choix(perimetre["portee"], profil.portees),
        "visibilite": _choix(perimetre["visibilite"], _VISIBILITES),
        "visibilite_demandee": _choix(perimetre["visibilite_demandee"], _VISIBILITES),
    }
    _exiger(isinstance(demande, Mapping) and demande, "Aucune section de stockage demandée.")
    _exiger(demande.keys() <= profil.sections.keys(), "Section de stockage hors du profil.")
    _objet(sections, profil.sections)
    smart_demande = couverture_smart is not None
    if smart_demande:
        _exiger("blocs" in demande and "bloc" in profil.sections["blocs"].types
                and "bloc" in profil.types and profil.types["bloc"].smart is not None,
                "Couverture SMART hors du profil de collecte.")
    sections_projetees = {}
    ressources = {}
    derives = []
    for nom, regle in sorted(profil.sections.items()):
        champs_demandes = demande.get(nom, frozenset())
        champs_facultatifs = {
            champ for type_ in regle.types for champ, configuration in _regles_champs(profil.types[type_])
            if not configuration.attendu
        }
        _exiger(type(champs_demandes) is frozenset and champs_demandes <= champs_facultatifs,
                "Champ demandé hors du profil de stockage.")
        section = _section(
            sections[nom], nom in demande, profil, perimetre, regle, champs_demandes, smart_demande and nom == "blocs",
        )
        sections_projetees[nom] = section
        if section["couverture"] == "inconnue":
            code = "couverture_non_etablie" if regle.couverture_attendue else "couverture_non_exigee"
            derives.append({"section": nom, "code": code})
        if section["ressources"] is not None:
            section["ressources"].sort(key=lambda ressource: _cle_identite(ressource["identite"]))
        for ressource in section["ressources"] or []:
            cle = _cle_identite(ressource["identite"])
            _exiger(cle not in ressources, "Identité de stockage dupliquée.")
            ressources[cle] = (nom, ressource)

    par_identite = {cle: ressource for cle, (_, ressource) in ressources.items()}
    information_incomplete = False
    if smart_demande:
        blocs = sections_projetees["blocs"]
        blocs_inventories = sum(bloc["identite"]["type_ressource"] == "bloc" for bloc in blocs["ressources"] or [])
        observations = sum(
            contrat_smart.observation_exploitable(bloc["smart"])
            for bloc in blocs["ressources"] or [] if "smart" in bloc
        )
        inventaire_complet = blocs["etat"] == "connu" and blocs["couverture"] == "complete"
        couverture_smart = contrat_smart.projeter_couverture_smart(
            couverture_smart, inventaire_complet, observations, blocs_inventories,
        )
        information_incomplete = couverture_smart["couverture"] != "complete"
        if blocs["etat"] not in _EXCLUS:
            derives.extend({"section": "blocs", "code": f"smart_{motif}"} for motif in couverture_smart["motifs"])
    for nom, ressource in ressources.values():
        identite = ressource["identite"]
        type_ = profil.types[identite["type_ressource"]]
        regles = dict(_regles_champs(type_))
        for champ, info in _champs(ressource):
            cible = {"section": nom, "ressource": identite, "champ": champ}
            if champ in _TAUX and info["etat"] == "connu":
                valeur, code = _calculer_taux(champ, info, ressource, par_identite, type_.taux.get(champ, ()))
                if code is None:
                    info["valeur"] = valeur
                else:
                    _exiger("inconnu" in type_.champs[champ].etats, "Un calcul de stockage doit admettre l’état inconnu.")
                    info.clear()
                    info.update(etat="inconnu", valeur=None)
                    derives.append({**cible, "code": code})
            if info["etat"] == "indisponible":
                derives.append({**cible, "code": "information_indisponible"})
            if champ == "relations" and any(
                relation["etat"] == "non_resolue" and type_.relations[relation["type"]].exige_resolution
                for relation in info["valeur"] or []
            ):
                derives.append({**cible, "code": "relation_non_resolue"})
            if info.get("completude") == "partielle" or (
                regles[champ].attendu and info["etat"] in {"inconnu", "indisponible"}
            ):
                information_incomplete = True

    codes_collecte = (profil.diagnostics.keys() - _DIAGNOSTICS.keys()) | {
        "lignes_rejetees", "couverture_limitee",
    }
    for donnee in _liste(diagnostics):
        _objet(donnee, {"section", "code"}, {"ressource", "champ", "nombre"})
        _choix(donnee["code"], codes_collecte)
    diagnostics_projetes, degrade = _diagnostics(diagnostics, profil, sections_projetees, ressources, derives)
    etats = [sections_projetees[nom]["etat"] for nom in demande
             if sections_projetees[nom]["etat"] != "non_applicable"]
    statut: StatutCollecte = "complete"
    if etats:
        if "connu" not in etats:
            statut = "indisponible"
        elif degrade or information_incomplete or any(etat != "connu" for etat in etats):
            statut = "partielle"

    for ressource in par_identite.values():
        for info in ressource["capacites"].values():
            if info["etat"] == "connu":
                info["valeur"] = str(info["valeur"])
    return {
        "statut": statut, "perimetre": perimetre,
        "sections": sections_projetees, "diagnostics": diagnostics_projetes,
        **({"couverture_smart": couverture_smart} if smart_demande else {}),
    }
