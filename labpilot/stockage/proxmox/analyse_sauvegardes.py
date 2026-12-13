"""Analyse locale de quatre instantanés Proxmox du même environnement."""

from collections import defaultdict
from datetime import datetime

from .validation_analyse import valider_entrees


_MAX_PREUVES = 8
_US = 1_000_000


def _identifiant(ressource):
    return ressource["identite"]["identifiant_natif"]


def _index_taches(taches, vmids):
    """Chaque ensemble contient au plus 256 identifiants de tâches."""
    absents = {d["ressource"]["identifiant_natif"] for d in taches["diagnostics"]
               if d["code"] == "champ_absent" and d["champ"] == "attributs.noeud"}
    index = defaultdict(set)
    for tache in taches["sections"]["taches"]["ressources"] or []:
        activation = tache["etat_administratif"]["valeur"]
        if activation == "desactive":
            continue
        cle = _identifiant(tache)
        attrs = {k: v["valeur"] for k, v in tache["attributs"].items()}
        if activation == "active" and tache["attributs"]["planification"]["etat"] == "connu":
            index["programmees"].add(cle)
        if cle in absents:
            index["sans_restriction"].add(cle)
        else:
            index["restreintes"].add(cle)
            index["noeud", attrs["noeud"]].add(cle)
        selection = attrs["selection"]
        if selection == "pool":
            index["pools"].add(cle)
            index["pool", attrs["pool"]].add(cle)
        elif selection in ("liste", "exclusions"):
            if selection == "exclusions":
                index["globales"].add(cle)
            for vmid in attrs["invites" if selection == "liste" else "exclusions"]:
                if vmid in vmids:
                    index[selection, vmid].add(cle)
        else:
            index["globales" if selection == "toutes" else "selection_inconnue"].add(cle)
    return index


def _couverture(machine, index, complete):
    vmid = machine["vmid"]
    noeud, pool = machine["noeud"]["valeur"], machine["pool"]["valeur"]
    selection = (index["globales"] - index["exclusions", vmid]) | index["liste", vmid]
    possibles = selection | index["selection_inconnue"]
    if pool is None:
        possibles |= index["pools"]
    else:
        selection |= index["pool", pool]
        possibles |= index["pool", pool]
    autorisees = index["sans_restriction"].copy()
    if noeud is not None:
        autorisees |= index["noeud", noeud]
    compatibles = autorisees | (index["restreintes"] if noeud is None else index["noeud", None])
    certaines = selection & autorisees & index["programmees"]
    incertaines = (possibles & compatibles) - certaines
    if certaines:
        etat = "couverte"
    elif incertaines or not complete:
        etat = "indeterminee"
    else:
        etat = "sans_tache_identifiee"
    return {"etat": etat, "nombre": len(certaines), "taches": sorted(certaines)[:_MAX_PREUVES],
            "nombre_incertaines": len(incertaines), "incertaines": sorted(incertaines)[:_MAX_PREUVES]}


def _index_archives(archives):
    index = defaultdict(list)
    ambigues = set()
    for archive in archives["sections"]["sauvegardes"]["ressources"] or []:
        champs = archive["attributs"]
        cle = (champs["type_invite"]["valeur"], champs["vmid"]["valeur"])
        if None in cle:
            ambigues.add(cle)
        else:
            index[cle].append((_identifiant(archive), champs["creation_unix"]["valeur"]))
    return index, ambigues


def _archives(machine, index, ambigues, complete, reference_us, seuil):
    genre, vmid = machine["type"], machine["vmid"]
    candidates = index.get((genre, vmid), [])
    ambiguite = bool(ambigues.intersection({(None, vmid), (genre, None), (None, None)}))
    exhaustive = complete and not ambiguite
    presence = "visible" if candidates else ("aucune_visible" if exhaustive else "indeterminee")
    dates = defaultdict(list)
    futures = inconnues = 0
    for cle, date in candidates:
        if date is None:
            inconnues += 1
        elif date * _US > reference_us:
            futures += 1
        else:
            dates[date].append(cle)
    derniere = max(dates, default=None)
    preuves = sorted(dates.get(derniere, []))
    age_us = None if derniere is None else reference_us - derniere * _US
    fiable = age_us is not None and exhaustive and not futures and not inconnues
    depasse = age_us > seuil * _US if fiable and seuil is not None else None
    return {
        "etat": presence, "nombre_candidates": len(candidates), "identite_incomplete_possible": ambiguite,
        "candidates": [cle for cle, _ in candidates[:_MAX_PREUVES]],
        "dates_inconnues": inconnues, "dates_futures": futures,
        "derniere_date_valide_unix": derniere, "nombre_a_cette_date": len(preuves),
        "archives_a_cette_date": preuves[:_MAX_PREUVES],
        "anciennete_secondes": age_us // _US if age_us is not None else None,
        "derniere_date_etablie": fiable, "seuil_depasse": depasse,
    }


def _historique(historique, machines):
    par_vmid = defaultdict(list)
    non_attribuables = []
    # Une seule projection par exécution, au plus 3 200 au total.
    for execution in historique["executions"] or []:
        vmid = execution["vmid_candidat"]
        cible = par_vmid[vmid] if vmid in machines else non_attribuables
        cible.append(dict(execution))
    return par_vmid, non_attribuables if historique["executions"] is not None else None


def analyser_sauvegardes_proxmox(invites: dict, taches: dict, archives: dict, historique: dict,
                                  reference_utc: datetime, seuil_max_secondes: int | None = None) -> dict:
    """Compare les déclarations et les observations visibles sans attribution historique certaine."""
    reference_us = valider_entrees(invites, taches, archives, historique, reference_utc, seuil_max_secondes)
    machines = invites["machines"]
    vmids = {m["vmid"] for m in machines or []}
    index = _index_taches(taches, vmids)
    par_identite, ambigues = _index_archives(archives)
    executions, autres = _historique(historique, vmids)
    analyses = []
    for machine in machines or []:
        vmid = machine["vmid"]
        analyses.append({
            "vmid": vmid, "type": machine["type"], "etat": machine["etat"]["valeur"],
            "couverture_programmee": _couverture(machine, index, taches["statut"] == "complete"),
            "archives": _archives(machine, par_identite, ambigues, archives["statut"] == "complete",
                                  reference_us, seuil_max_secondes),
            "executions_candidates": executions.get(vmid, []) if autres is not None else None,
        })
    return {
        "reference_utc": reference_utc.isoformat(timespec="microseconds").replace("+00:00", "Z"),
        "seuil_max_secondes": seuil_max_secondes, "visibilite": "visible_par_compte",
        "collectes": {"invites": invites["statut"], "taches": taches["statut"],
                      "archives": archives["statut"], "historique": historique["statut"]},
        "machines": analyses if machines is not None else None,
        **{nom: [{"vmid": m["vmid"], "type": m["type"]} for m in invites[nom]]
           if invites[nom] is not None else None for nom in ("templates", "indetermines")},
        "historique": {"fenetre": dict(historique["fenetre"]), "couverture": historique["couverture"],
                       "exploitabilite": historique["exploitabilite"], "non_attribuables": autres},
    }
