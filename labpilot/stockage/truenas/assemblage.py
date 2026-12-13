"""Profil commun de stockage, sans somme ni publication des identifiants natifs sensibles."""

from ..stockage_contrats import (
    FormatIdentifiant, ProfilCollecte, ProfilRessource, RegleChamp, RegleDiagnostic, RegleRelation,
    RegleSection, construire_resultat_stockage,
)
from .normalisation import (
    ETATS_REPLICATION, ETATS_SCRUB, ETATS_ZFS, LIBRE, PROVISION, SANS_OBJET, TOTAL, UTILISE,
)


_ANCRAGE = {"source": "truenas", "equipement": "truenas_configure"}
_METHODE = "api_truenas_25_10"
_PORTEE = "ressource_truenas"
_FORMAT = FormatIdentifiant(r"[a-z0-9.]+", 1, 96)
_INACTIF = RegleChamp(False, {"non_demande"})
_BASE = ("etat_administratif", "etat_natif", "sante", "relations", "disponibilite")
_TAUX = ("utilisation_reelle", "provisionnement_logique")
_MESURES = {TOTAL, LIBRE, UTILISE, PROVISION}
_METRIQUES = {"nombre_erreurs", "quota_octets", "quota_reference_octets", "ratio_compression_rapporte"}
_ERREURS = {
    "configuration_absente", "configuration_invalide", "destination_refusee", "dependance_absente",
    "authentification", "version_non_qualifiee", "tls", "connexion", "delai_depasse", "limite_collecte",
    "protocole_invalide", "json_invalide", "methode_indisponible", "erreur_rpc", "structure_invalide",
    "appel_refuse", "collecte_interrompue", "topologie_inconnue",
}


def _regle(nom):
    if nom in ("debut_utc", "fin_utc", "date_etat_utc", "nombre_erreurs", "etat_natif"):
        return RegleChamp(True, {"connu", "inconnu", "non_applicable"}, {_METHODE}, {_PORTEE},
                          non_applicable=lambda _, faits: faits.get(nom, False))
    return RegleChamp(True, {"connu", "inconnu"}, {_METHODE}, {_PORTEE})


def _type(*noms, etats=()):
    champs = dict.fromkeys((*_BASE, *_TAUX), _INACTIF)
    metriques, attributs = {}, {}
    for nom in noms:
        if nom in _METRIQUES:
            metriques[nom] = _regle(nom)
        elif nom in _BASE or nom in _MESURES:
            champs[nom] = _regle(nom)
        else:
            attributs[nom] = _regle(nom)
    return ProfilRessource(
        _FORMAT, champs, etats_natifs=etats, metriques=metriques, attributs=attributs,
        faits_booleens=set(noms) & {"debut_utc", "fin_utc", "date_etat_utc", "nombre_erreurs", "etat_natif"},
        relations={"rattache_a": RegleRelation({"declaree": {_METHODE}})} if "relations" in noms else {},
    )


_TYPES = {
    "pools": _type(TOTAL, LIBRE, UTILISE, "sante", "etat_natif", etats=ETATS_ZFS),
    "vdevs": _type("type_vdev", "classe_vdev", "etat_natif", "relations", etats=ETATS_ZFS),
    "disques": _type(TOTAL, "type_disque", "etat_natif", "relations", etats=ETATS_ZFS),
    "datasets": _type(UTILISE, LIBRE, "quota_octets", "quota_reference_octets",
                      "compression", "ratio_compression_rapporte", "relations"),
    "zvols": _type(UTILISE, PROVISION, "compression", "ratio_compression_rapporte", "relations"),
    "snapshots": _type(UTILISE, "relations"),
    "scrubs": _type("etat_natif", "debut_utc", "fin_utc", "nombre_erreurs", "relations", etats=ETATS_SCRUB),
    "taches_scrub": _type("etat_administratif", "relations"),
    "replications": _type("etat_administratif", "etat_natif", "date_etat_utc", etats=ETATS_REPLICATION),
}
_PROFIL = ProfilCollecte(
    source="truenas", sections={nom: RegleSection({nom}, {_METHODE}) for nom in _TYPES}, types=_TYPES,
    methodes={_METHODE}, portees={_PORTEE}, equipement=FormatIdentifiant("truenas_configure", 17, 17),
    reference_native=_FORMAT, observation=_FORMAT,
    diagnostics={
        **dict.fromkeys(_ERREURS, RegleDiagnostic("erreur", True)),
        "identifiant_duplique": RegleDiagnostic("erreur", True),
        "capacites_incoherentes": RegleDiagnostic("erreur", True, {"ressource"}),
        "champs_incomplets": RegleDiagnostic("limitation", True, {"ressource"}),
    },
)


def _identite(nom, cle):
    return {**_ANCRAGE, "type_ressource": nom, "identifiant_natif": cle}


def _ressource(nom, observation, diagnostics):
    profil = _TYPES[nom]
    origine = {**_ANCRAGE, "methode": _METHODE}
    identite = _identite(nom, observation.cle)
    faits = {}
    causes = observation.causes.copy()

    def info(champ):
        valeur = observation.valeurs.get(champ)
        if champ == "relations" and observation.parent:
            valeur = [{"type": "rattache_a", "etat": "declaree", "provenance": origine,
                       "cible": _identite(*observation.parent)}]
        if valeur is SANS_OBJET:
            faits[champ] = True
            return {"etat": "non_applicable", "valeur": None}
        if valeur is None:
            causes.add("champs_incomplets")
            return {"etat": "inconnu", "valeur": None}
        provenance = origine
        if champ in _MESURES or champ in _METRIQUES:
            nature = "physique" if nom == "pools" else "logique"
            mesure = {"ressource": identite, "nature": nature, "portee": _PORTEE}
            provenance = {**origine, "perimetre_mesure": mesure}
        return {"etat": "connu", "valeur": valeur, "provenance": provenance}

    def standard(champ):
        return info(champ) if profil.champs[champ].attendu else {"etat": "non_demande", "valeur": None}

    resultat = {
        "identite": identite, "faits": faits, **{c: standard(c) for c in _BASE},
        "occupation": {c: standard(c) for c in _TAUX},
        "capacites": {c: info(c) for c in profil.champs.keys() & _MESURES},
    }
    for groupe in ("attributs", "metriques"):
        if regles := getattr(profil, groupe):
            resultat[groupe] = {c: info(c) for c in regles}
    diagnostics.extend({"section": nom, "code": code, "ressource": identite} for code in causes)
    return resultat


def assembler(lots):
    sections, diagnostics = {}, []
    for nom, lot in lots.items():
        debut = len(diagnostics)
        if lot.erreur:
            code = lot.erreur if lot.erreur in _ERREURS else "collecte_interrompue"
            diagnostics.append({"section": nom, "code": code})
        diagnostics.extend({"section": nom, "code": cause} for cause in lot.causes)
        if lot.rejets:
            diagnostics.append({"section": nom, "code": "lignes_rejetees", "nombre": lot.rejets})
        ressources = [_ressource(nom, ligne, diagnostics) for ligne in lot.lignes]
        incomplet = len(diagnostics) > debut
        if incomplet and not ressources:
            etat, couverture, ressources = "indisponible", "inconnue", None
        elif incomplet:
            etat, couverture = "connu", "limitee"
            diagnostics.append({"section": nom, "code": "couverture_limitee"})
        else:
            etat, couverture = "connu", "complete"
        sections[nom] = {"etat": etat, "ressources": ressources, "couverture": couverture,
                         "nombre_rejets": lot.rejets}
    perimetre = {**_ANCRAGE, "portee": _PORTEE, "visibilite": "visible_par_compte",
                 "visibilite_demandee": "visible_par_compte"}
    return construire_resultat_stockage(_PROFIL, perimetre, dict.fromkeys(sections, frozenset()), sections, diagnostics)
