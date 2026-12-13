"""Validation des quatre résultats publics à la frontière du moteur pur."""

from datetime import datetime, timedelta, timezone

from ..stockage_contrats import CAPACITE_MAX, construire_resultat_stockage
from . import assemblage_archives, invites_sauvegardes, sauvegardes, validation_historique
from .assemblage import _CLUSTER


def _exiger(condition):
    if not condition:
        raise ValueError


def _archive_interne(archive):
    # Le constructeur reçoit des entiers et publie les tailles en décimal textuel.
    champs = dict(archive["attributs"])
    for nom in ("taille_rapportee_octets", "taille_approximative_octets"):
        valeur = champs[nom]["valeur"]
        if valeur is not None:
            _exiger(type(valeur) is str and 1 <= len(valeur) <= len(str(CAPACITE_MAX))
                    and valeur.isascii() and valeur.isdecimal())
            champs[nom] = dict(champs[nom], valeur=int(valeur))
    return dict(archive, attributs=champs)


def _stockage(resultat, profil, demande, plafonds):
    # Rejouer le contrat commun en lui laissant recalculer les niveaux et
    # diagnostics dérivés. Aucune donnée libre ne traverse cette frontière.
    sections = resultat["sections"]
    _exiger(type(sections) is dict and sections.keys() == plafonds.keys())
    for nom, maximum in plafonds.items():
        lignes = sections[nom]["ressources"]
        _exiger(lignes is None or (type(lignes) is list and len(lignes) <= maximum))
        if nom == "sauvegardes" and lignes:
            ressources = [_archive_interne(a) for a in lignes]
            sections = dict(sections, sauvegardes=dict(sections[nom], ressources=ressources))
    perimetre = resultat["perimetre"]
    _exiger(perimetre == {
        "source": "proxmox", "equipement": _CLUSTER, "portee": "cluster",
        "visibilite": "visible_par_compte", "visibilite_demandee": "visible_par_compte",
    })
    diagnostics = [{k: v for k, v in d.items() if k != "niveau"}
                   for d in resultat["diagnostics"] if d["code"] != "couverture_non_etablie"]
    _exiger(construire_resultat_stockage(profil, perimetre, demande, sections, diagnostics) == resultat)


def _verifier_selections(taches):
    absents = {(d["ressource"]["identifiant_natif"], d["champ"])
               for d in taches["diagnostics"] if d["code"] == "champ_absent"}
    for tache in taches["sections"]["taches"]["ressources"] or []:
        cle = tache["identite"]["identifiant_natif"]
        _exiger(tache["etat_administratif"]["valeur"] in (None, "active", "desactive"))
        champs = tache["attributs"]
        presents = set()
        for option, champ in sauvegardes._CHAMPS.items():
            if (cle, "attributs." + champ) in absents:
                _exiger(champs[champ]["etat"] == "inconnu")
            else:
                presents.add(option)
        selection, _ = sauvegardes._selection(presents, champs)
        _exiger(selection == champs["selection"]["valeur"])


def valider_entrees(invites, taches, archives, historique, reference_utc, seuil):
    if (type(reference_utc) is not datetime or reference_utc.tzinfo is None
            or reference_utc.utcoffset() != timedelta(0)):
        raise ValueError("Instant UTC explicite requis.")
    if seuil is not None and (type(seuil) is not int or not 0 <= seuil < 2**53):
        raise ValueError("Seuil en secondes entières positives ou nulles requis.")
    try:
        invites_sauvegardes._valider_resultat(invites)
        validation_historique.valider_resultat(historique)
        _stockage(taches, sauvegardes._PROFIL, {"taches": sauvegardes._DEMANDE},
                  {"taches": sauvegardes._MAX_TACHES})
        _verifier_selections(taches)
        _stockage(archives, assemblage_archives._PROFIL, assemblage_archives._DEMANDE,
                  {"destinations": 1024, "sauvegardes": 10_000})
    except (ValueError, RuntimeError, TypeError, KeyError, AttributeError, IndexError, OverflowError):
        raise ValueError("Contrat d’entrée de l’analyse des sauvegardes invalide.") from None
    return (reference_utc - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(microseconds=1)
