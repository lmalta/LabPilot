"""Projection par liste blanche. Aucun paramètre de connexion du stockage ne sort."""

from ..stockage_contrats import CAPACITE_MAX
from .validation import indicateur, liste_declaree, valider_attribut


CAPACITES = {
    "total": "capacite_totale_octets",
    "used": "capacite_utilisee_octets",
    "avail": "capacite_disponible_octets",
}
TAUX = ("utilisation_reelle", "provisionnement_logique")
INACTIFS = ("sante", "relations", "etat_natif")
# Plugins dont status() rapporte des composantes du même espace.
_CAPACITES_COMPARABLES = {"dir", "lvm", "lvmthin", "zfspool", "zfs", "rbd"}


def _absent(etat="non_demande"):
    return {"etat": etat, "valeur": None}


def _connu(valeur, provenance):
    return {"etat": "connu", "valeur": valeur, "provenance": provenance}


def _lire(ligne, cle, convertir, causes):
    if cle not in ligne:
        causes.add("champ_absent")
    elif ligne[cle] is None:
        causes.add("champ_nul")
    else:
        try:
            return convertir(ligne[cle])
        except ValueError:
            causes.add("champ_invalide")
    return None


def _octets(valeur):
    if type(valeur) is not int or not 0 <= valeur <= CAPACITE_MAX:
        raise ValueError("Capacité Proxmox invalide.")
    return valeur


def _verifier_capacites(valeurs, causes):
    total = valeurs["total"]
    if total is None:
        return
    conflits = {cle for cle in ("used", "avail") if valeurs[cle] is not None and valeurs[cle] > total}
    if conflits:
        # Impossible de départager les deux termes. Le troisième peut rester indépendant.
        conflits.add("total")
    elif (valeurs["used"] is not None and valeurs["avail"] is not None
          and valeurs["used"] + valeurs["avail"] > total):
        conflits = set(CAPACITES)
    if conflits:
        causes.add("capacites_incoherentes")
        for cle in conflits:
            valeurs[cle] = None


def _mesures(ligne, ressource, origine, causes):
    active = _lire(ligne, "active", indicateur, causes)
    if active is None:
        ressource["disponibilite"] = _absent("inconnu")
        ressource["capacites"] = {nom: _absent("inconnu") for nom in CAPACITES.values()}
        return

    # storage_info initialise les trois compteurs à zéro avant de consulter le plugin.
    ressource["disponibilite"] = _connu("accessible" if active else "inaccessible", origine)
    if active is False:
        ressource["capacites"] = {nom: _absent("indisponible") for nom in CAPACITES.values()}
        return
    valeurs = {cle: _lire(ligne, cle, _octets, causes) for cle in CAPACITES}
    if ressource["attributs"]["type_stockage"]["valeur"] in _CAPACITES_COMPARABLES:
        _verifier_capacites(valeurs, causes)
    mesure = {**origine, "perimetre_mesure": {
        "ressource": ressource["identite"], "portee": "stockage_noeud", "nature": "logique",
    }}
    ressource["capacites"] = {
        nom: _connu(valeurs[cle], mesure) if valeurs[cle] is not None else _absent("inconnu")
        for cle, nom in CAPACITES.items()
    }


def normaliser(ligne, origine, declaration):
    causes = set()
    identite = {"source": "proxmox", "equipement": origine["equipement"],
                "type_ressource": "stockage_proxmox", "identifiant_natif": ligne["storage"]}
    attributs = {}

    def attribut(nom, cle, convertir):
        valeur = _lire(ligne, cle, convertir, causes)
        attributs[nom] = _absent("inconnu") if valeur is None else _connu(valeur, origine)

    attribut("type_stockage", "type", lambda v: valider_attribut("type_stockage", v))
    if declaration:
        # Options de configuration facultatives. Une valeur JSON null reste invalide.
        enabled = True if "disable" not in ligne else _lire(ligne, "disable", lambda v: not indicateur(v), causes)
        if "nodes" in ligne:
            attribut("noeuds_autorises", "nodes", lambda v: liste_declaree("noeuds_autorises", v))
        else:
            attributs["noeuds_autorises"] = _connu([], origine)
        attribut("contenus_autorises", "content", lambda v: liste_declaree("contenus_autorises", v))
    else:
        enabled = _lire(ligne, "enabled", indicateur, causes)
    if declaration and "shared" not in ligne:
        attributs["partage"] = _connu(False, origine)
    else:
        attribut("partage", "shared", indicateur)

    ressource = {
        "identite": identite, "attributs": attributs, "capacites": {},
        "occupation": {nom: _absent() for nom in TAUX},
        **{nom: _absent() for nom in INACTIFS},
        "etat_administratif": _absent("inconnu") if enabled is None else _connu(
            "active" if enabled else "desactive", origine,
        ),
        "disponibilite": _absent(),
    }
    if not declaration:
        ressource["faits"] = {"desactive": enabled is False}
        if enabled is False:
            if "active" in ligne and _lire(ligne, "active", indicateur, causes):
                causes.add("activation_incoherente")
            ressource["disponibilite"] = _absent("non_applicable")
            ressource["capacites"] = {nom: _absent("non_applicable") for nom in CAPACITES.values()}
        else:
            _mesures(ligne, ressource, origine, causes)
    return ressource, causes
