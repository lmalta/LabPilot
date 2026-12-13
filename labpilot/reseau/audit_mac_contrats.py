"""Contrat de l’audit des MAC déclarées dans les invités Proxmox."""

from collections import Counter, defaultdict
from itertools import combinations, islice, product

from .reseau_contrats import (
    CODES_DIAGNOSTIC,
    _booleen,
    _champs,
    _choix,
    _cle_interface_invitee_canonique,
    _entier,
    _interface,
    _liste,
    _mac,
    _mac_eligible,
    _noeud,
    _objet,
    _vlan,
)


_MAX_CONFIGURATIONS = 500
_MAX_EVALUATIONS = 200
_COMPTEURS = (
    "cibles_non_resolues", "completes", "partielles", "indisponibles", "non_tentees", "interrompues",
)
_CODES_AUDIT = CODES_DIAGNOSTIC | {
    "cible_non_resolue", "plafond_configurations", "budget_temps_atteint", "collecte_interrompue",
}


def construire_audit_mac(couverture: dict, occurrences: list, *, diagnostics: list | None = None) -> dict:
    """Valide la couverture et produit uniquement des preuves déclaratives."""
    couverture = _couverture(couverture)
    diagnostics = _liste(
        [] if diagnostics is None else diagnostics, _diagnostic,
        cle=lambda d: (d["source"], d.get("vmid", 0), d["code"], d.get("nombre", 0)),
    )
    if couverture["recenses"] is None and not any(d["source"] == "inventaire" for d in diagnostics):
        raise ValueError("Un inventaire indisponible exige un diagnostic.")

    par_mac = defaultdict(list)
    identites = {}
    preuves = {}
    for mac, membre in _liste(occurrences, _occurrence, cle=lambda entree: entree[0]):
        vmid = membre["vmid"]
        identite = (membre["type"], membre["noeud"], membre["etat"])
        if identites.setdefault(vmid, identite) != identite:
            raise ValueError("Identité ou état incohérent pour un même invité.")
        reference = (vmid, membre["interface"])
        preuve = preuves.setdefault(reference, {})
        if mac in preuve or (preuve and (
            membre["qualite"] == "validee" or "validee" in preuve.values()
        )):
            raise ValueError("Occurrences MAC incohérentes pour une même interface.")
        preuve[mac] = membre["qualite"]
        if _mac_eligible(mac):
            par_mac[mac].append(membre)

    exploitables = couverture["completes"] + couverture["partielles"]
    invites_avec_indices = {
        vmid for (vmid, _), preuve in preuves.items() if "indice_ligne_rejetee" in preuve.values()
    }
    if len(identites) > exploitables or len(invites_avec_indices) > couverture["partielles"]:
        raise ValueError("Occurrences incompatibles avec la couverture de l’audit.")

    statut = "indisponible"
    if couverture["recenses"] is not None:
        if couverture["completes"] == couverture["recenses"]:
            statut = "complete"
        elif exploitables:
            statut = "partielle"

    groupes = [_groupe(mac, membres) for mac, membres in sorted(par_mac.items()) if len(membres) >= 2]
    _detailler_paires(groupes)

    if statut == "indisponible":
        constat = "indeterminable"
    elif any(groupe["constat"] == "doublon_declare" for groupe in groupes):
        constat = "doublons_declares_detectes"
    elif groupes:
        constat = "indices_a_confirmer"
    else:
        constat = "aucun_doublon_detecte"
    return {
        "statut": statut,
        "perimetre": {"visibilite": "invites_visibles_par_acl", "configuration": "courante"},
        "couverture": couverture,
        "constat": constat,
        "groupes": groupes,
        "nombre_paires": sum(groupe["nombre_paires"] for groupe in groupes),
        "evaluations_tronquees": any(groupe["evaluations_tronquees"] for groupe in groupes),
        "diagnostics": diagnostics,
    }


def _couverture(valeur):
    valeur = _objet(valeur)
    recenses = valeur.get("recenses")
    compteurs = {champ: _entier(valeur.get(champ)) for champ in _COMPTEURS}
    total = sum(compteurs.values())
    if recenses is None:
        if total or "recenses" not in valeur:
            raise ValueError("Un inventaire indisponible ne peut pas recenser de cibles.")
    elif _entier(recenses) != total:
        raise ValueError("Les compteurs de couverture doivent totaliser les invités recensés.")
    tentees = sum(compteurs[champ] for champ in ("completes", "partielles", "indisponibles", "interrompues"))
    if tentees > _MAX_CONFIGURATIONS:
        raise ValueError("Le plafond de configurations tentées est dépassé.")
    return {"recenses": recenses, **compteurs}


def _diagnostic(valeur):
    valeur = _objet(valeur)
    source = _choix(valeur.get("source"), ("inventaire", "configuration_courante", "audit"))
    code = _choix(valeur.get("code"), _CODES_AUDIT)
    resultat = {"source": source, "code": code}
    if "vmid" in valeur:
        if source != "configuration_courante":
            raise ValueError("Diagnostic individuel réservé à une configuration.")
        resultat["vmid"] = _entier(valeur["vmid"], 1)
    if "nombre" in valeur:
        resultat["nombre"] = _entier(valeur["nombre"], 1)
    return resultat


def _occurrence(valeur):
    valeur = _objet(valeur)
    qualite = _choix(valeur.get("qualite"), ("validee", "indice_ligne_rejetee"))
    interface = _cle_interface_invitee_canonique(valeur.get("interface"))
    champs_reseau = _champs(
        valeur, bridge=_interface, vlan=_vlan,
        trunks=lambda tags: sorted(set(_liste(tags, _vlan))), link_down=_booleen,
    )
    if qualite == "indice_ligne_rejetee" and any(
        champ["etat"] == "connu" for champ in champs_reseau.values()
    ):
        raise ValueError("Une ligne rejetée ne peut pas prouver son raccordement réseau.")
    return _mac(valeur.get("mac")), {
        "vmid": _entier(valeur.get("vmid"), 1),
        "type": _choix(valeur.get("type"), ("qemu", "lxc")),
        "noeud": _noeud(valeur.get("noeud")),
        "interface": interface,
        "qualite": qualite,
        "source": "proxmox_config_courante",
        **_champs(valeur, etat=lambda v: _choix(v, ("actif", "arrete"))),
        **champs_reseau,
    }


def _groupe(mac, membres):
    membres.sort(key=lambda membre: (membre["vmid"], membre["interface"]))
    par_invite = Counter(membre["vmid"] for membre in membres)
    noeuds = defaultdict(set)
    for membre in membres:
        noeuds[membre["noeud"]].add(membre["vmid"])
    categories = [
        nom for nom, present in (
            ("meme_invite", any(nombre > 1 for nombre in par_invite.values())),
            ("meme_noeud", any(len(vmids) > 1 for vmids in noeuds.values())),
            ("inter_noeuds", len(noeuds) > 1),
            ("mixte_qemu_lxc", len({membre["type"] for membre in membres}) > 1),
        ) if present
    ]
    nombre_paires = len(membres) * (len(membres) - 1) // 2
    validees = sum(membre["qualite"] == "validee" for membre in membres)
    return {
        "mac": mac,
        "constat": "doublon_declare" if validees >= 2 else "indice_a_confirmer",
        "categories": categories,
        "membres": membres,
        "nombre_paires": nombre_paires,
        "evaluations": [],
    }


def _detailler_paires(groupes):
    restantes = _MAX_EVALUATIONS
    for priorite in ("validees", "mixtes", "indices"):
        for groupe in groupes:
            if not restantes:
                break
            membres = groupe["membres"]
            evaluations = [_evaluation(paire, membres) for paire in islice(_paires(membres, priorite), restantes)]
            groupe["evaluations"].extend(evaluations)
            restantes -= len(evaluations)
    for groupe in groupes:
        groupe["evaluations_tronquees"] = len(groupe["evaluations"]) < groupe["nombre_paires"]


def _paires(membres, priorite):
    validees, indices = [], []
    for index, membre in enumerate(membres):
        (validees if membre["qualite"] == "validee" else indices).append(index)
    if priorite == "validees":
        yield from combinations(validees, 2)
    elif priorite == "mixtes":
        for validee, indice in product(validees, indices):
            yield min(validee, indice), max(validee, indice)
    else:
        yield from combinations(indices, 2)


def _evaluation(paire, membres):
    gauche, droite = (membres[index] for index in paire)
    etats = (gauche["etat"]["valeur"], droite["etat"]["valeur"])
    if None in etats:
        scenario = "etat_inconnu"
    elif etats[0] != etats[1]:
        scenario = "actif_arrete"
    else:
        scenario = "deux_actifs" if etats[0] == "actif" else "deux_arretes"
    validee = gauche["qualite"] == droite["qualite"] == "validee"
    preuves = ["mac_declaree_identique" if validee else "mac_identique_avec_indice"]
    if any(membre["link_down"]["valeur"] is True for membre in (gauche, droite)):
        preuves.append("interface_declaree_deconnectee")
    return {
        "paire": list(paire),
        "constat": "doublon_declare" if validee else "indice_a_confirmer",
        "scenario": scenario,
        "risque": "indetermine",
        "preuves": preuves,
        "limitations": ["domaine_l2_non_etabli", "aucune_observation_reseau"],
    }
