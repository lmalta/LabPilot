"""Supervision séquentielle des sauvegardes PVE, hors catalogue."""

from collections import Counter
from datetime import datetime, timezone

from .analyse_sauvegardes import _MAX_PREUVES, analyser_sauvegardes_proxmox
from .collecte_archives import inventaire_sauvegardes_proxmox
from .collecte_historique import historique_sauvegardes_proxmox
from .historique import valider_fenetre
from .invites_sauvegardes import inventaire_invites_sauvegardes_proxmox
from .sauvegardes import inventaire_taches_sauvegarde_proxmox


_COUVERTURE = ("couverte", "sans_tache_identifiee", "indeterminee")
_PRESENCE = ("visible", "aucune_visible", "indeterminee")
_SEUIL = ("depasse", "non_depasse", "indetermine", "non_demande")
_RESULTATS = ("succes", "avertissement", "echec", "en_cours", "indeterminee")


def _maintenant():
    return datetime.now(timezone.utc)


def _repartition(categories, valeurs):
    if valeurs is None:
        return dict.fromkeys(("denominateur", *categories))
    comptes = Counter(valeurs)
    return {"denominateur": sum(comptes.values()), **{k: comptes[k] for k in categories}}


def _seuil(machine, demande):
    if not demande:
        return "non_demande"
    depasse = machine["archives"]["seuil_depasse"]
    if depasse is None:
        return "indetermine"
    return "depasse" if depasse else "non_depasse"


def _synthese(analyse, archives, executions, autres):
    machines = analyse["machines"]
    demande = analyse["seuil_max_secondes"] is not None
    groupes = ("machines", "templates", "indetermines")
    effectifs = {k: len(analyse[k]) if analyse[k] is not None else None for k in groupes}
    total = sum(effectifs.values()) if machines is not None else None
    return {
        "invites": {"denominateur": total, **effectifs},
        "couverture_programmee": _repartition(_COUVERTURE, None if machines is None else
                                              (m["couverture_programmee"]["etat"] for m in machines)),
        "presence_archive": _repartition(_PRESENCE, None if machines is None else
                                         (m["archives"]["etat"] for m in machines)),
        "anciennete": _repartition(_SEUIL, None if machines is None else
                                    (_seuil(m, demande) for m in machines)),
        "archives": {"denominateur": len(archives) if archives is not None else None,
                     "non_attribuees": len(autres) if autres is not None else None},
        "executions": _repartition(_RESULTATS, None if executions is None else
                                   (e["resultat"] for e in executions)),
    }


def _non_attribuees(archives, machines):
    if archives is None:
        return None
    # Les preuves du moteur sont plafonnées. Comparer les clés sur tout l'inventaire.
    cles = {(m["type"], m["vmid"]) for m in machines or []}
    autres = []
    for archive in archives:
        champs = archive["attributs"]
        cle = (champs["type_invite"]["valeur"], champs["vmid"]["valeur"])
        if cle not in cles:
            autres.append({"identite": archive["identite"]["identifiant_natif"],
                           "type_invite": cle[0], "vmid": cle[1],
                           "creation_unix": champs["creation_unix"]["valeur"]})
    return autres


def _qualite(sources):
    statuts = {source["statut"] for source in sources.values()}
    if statuts == {"indisponible"}:
        return "indisponible"
    return "complete" if statuts == {"complete"} else "partielle"


def _bilan(source):
    # Conserver la portée et les limites sans dupliquer les lignes déjà analysées.
    if "sections" in source:
        return {"statut": source["statut"], "perimetre": source["perimetre"],
                "diagnostics": source["diagnostics"],
                "sections": {nom: {k: v for k, v in section.items() if k != "ressources"}
                             for nom, section in source["sections"].items()}}
    return {k: v for k, v in source.items() if k not in ("machines", "templates", "indetermines", "executions")}


def _exiger(condition):
    if not condition:
        raise ValueError


def _verifier_repartition(bilan, categories, total):
    _exiger(type(bilan) is dict and bilan.keys() == {"denominateur", *categories})
    if total is None:
        _exiger(all(v is None for v in bilan.values()))
    else:
        _exiger(all(type(v) is int and v >= 0 for v in bilan.values()))
        _exiger(bilan["denominateur"] == total == sum(bilan[k] for k in categories))


def _verifier_preuves(liste, nombre, maximum):
    _exiger(type(nombre) is int and 0 <= nombre <= maximum)
    _exiger(type(liste) is list and len(liste) == min(nombre, _MAX_PREUVES))
    _exiger(liste == sorted(set(liste)))


def _verifier_analyse(analyse, sources, reference, seuil):
    _exiger(analyse.keys() == {"reference_utc", "seuil_max_secondes", "visibilite", "collectes",
                              "machines", "templates", "indetermines", "historique"})
    _exiger(analyse["reference_utc"] == reference.isoformat(timespec="microseconds").replace("+00:00", "Z"))
    _exiger(analyse["seuil_max_secondes"] == seuil and type(analyse["seuil_max_secondes"]) is type(seuil))
    _exiger(analyse["visibilite"] == "visible_par_compte")
    _exiger(analyse["collectes"] == {k: v["statut"] for k, v in sources.items()})
    historique = analyse["historique"]
    _exiger(historique.keys() == {"fenetre", "couverture", "exploitabilite", "non_attribuables"})
    for k in ("fenetre", "couverture", "exploitabilite"):
        _exiger(historique[k] == sources["historique"][k])
    taches = {t["identite"]["identifiant_natif"]
              for t in sources["taches"]["sections"]["taches"]["ressources"] or []}
    archives = {}
    for archive in sources["archives"]["sections"]["sauvegardes"]["ressources"] or []:
        champs = archive["attributs"]
        archives[archive["identite"]["identifiant_natif"]] = (
            champs["type_invite"]["valeur"], champs["vmid"]["valeur"], champs["creation_unix"]["valeur"],
        )
    for groupe in ("machines", "templates", "indetermines"):
        origine, lignes = sources["invites"][groupe], analyse[groupe]
        if origine is None:
            _exiger(lignes is None)
            continue
        _exiger(type(lignes) is list and len(lignes) == len(origine))
        for invite, ligne in zip(origine, lignes):
            identite = {"type": invite["type"], "vmid": invite["vmid"]}
            if groupe != "machines":
                _exiger(ligne == identite)
                continue
            _exiger(ligne.keys() == {"type", "vmid", "etat", "couverture_programmee", "archives",
                                     "executions_candidates"})
            _exiger(identite.items() <= ligne.items() and ligne["etat"] == invite["etat"]["valeur"])
            couverture = ligne["couverture_programmee"]
            _exiger(couverture.keys() == {
                "etat", "nombre", "taches", "nombre_incertaines", "incertaines",
            })
            _verifier_preuves(couverture["taches"], couverture["nombre"], len(taches))
            _verifier_preuves(couverture["incertaines"], couverture["nombre_incertaines"], len(taches))
            _exiger(set(couverture["taches"] + couverture["incertaines"]) <= taches)
            _exiger(set(couverture["taches"]).isdisjoint(couverture["incertaines"]))
            _exiger((couverture["etat"] == "couverte") == bool(couverture["nombre"]))
            if couverture["etat"] == "sans_tache_identifiee":
                _exiger(not couverture["nombre_incertaines"] and sources["taches"]["statut"] == "complete")
            a = ligne["archives"]
            _exiger(a.keys() == {
                "etat", "nombre_candidates", "identite_incomplete_possible", "candidates", "dates_inconnues",
                "dates_futures", "derniere_date_valide_unix", "nombre_a_cette_date", "archives_a_cette_date",
                "anciennete_secondes", "derniere_date_etablie", "seuil_depasse",
            })
            _verifier_preuves(a["candidates"], a["nombre_candidates"], len(archives))
            _verifier_preuves(a["archives_a_cette_date"], a["nombre_a_cette_date"], a["nombre_candidates"])
            _exiger((a["etat"] == "visible") == bool(a["nombre_candidates"]))
            for cle in a["candidates"] + a["archives_a_cette_date"]:
                _exiger(archives[cle][:2] == (ligne["type"], ligne["vmid"]))
            for cle in a["archives_a_cette_date"]:
                _exiger(archives[cle][2] == a["derniere_date_valide_unix"])
            _exiger(type(a["derniere_date_etablie"]) is bool and type(a["identite_incomplete_possible"]) is bool)
            for k in ("dates_inconnues", "dates_futures"):
                _exiger(type(a[k]) is int and 0 <= a[k] <= a["nombre_candidates"])
            _exiger(a["dates_inconnues"] + a["dates_futures"] + a["nombre_a_cette_date"] <= a["nombre_candidates"])
            if a["nombre_a_cette_date"]:
                _exiger(type(a["derniere_date_valide_unix"]) is int)
                _exiger(type(a["anciennete_secondes"]) is int and a["anciennete_secondes"] >= 0)
            else:
                _exiger(a["derniere_date_valide_unix"] is None and a["anciennete_secondes"] is None)
                _exiger(not a["derniere_date_etablie"])
            if seuil is None or not a["derniere_date_etablie"]:
                _exiger(a["seuil_depasse"] is None)
            else:
                _exiger(type(a["seuil_depasse"]) is bool)


def _valider_sortie(r, sources, reference, seuil, autorisation):
    """Contrôler la projection et la conservation des preuves des entrées validées."""
    try:
        _exiger(type(r) is dict and r.keys() == {
            "statut", "activation_stockage_autorisee", "collectes", "analyse", "synthese", "archives_non_attribuees",
        })
        _exiger(r["activation_stockage_autorisee"] is autorisation and r["statut"] == _qualite(sources))
        _exiger(r["collectes"] == {k: _bilan(v) for k, v in sources.items()})
        analyse = r["analyse"]
        _verifier_analyse(analyse, sources, reference, seuil)
        machines = analyse["machines"]
        n = len(machines) if machines is not None else None
        invites = sources["invites"]
        total = None if invites["machines"] is None else invites["observations_examinees"] - invites["observations_rejetees"]
        archives = sources["archives"]["sections"]["sauvegardes"]["ressources"]
        autres = r["archives_non_attribuees"]
        _exiger(autres == _non_attribuees(archives, invites["machines"]))
        if archives is not None:
            _exiger(len(autres) + sum(m["archives"]["nombre_candidates"] for m in machines or []) == len(archives))
        executions = sources["historique"]["executions"]
        isolees = analyse["historique"]["non_attribuables"]
        _exiger((isolees is None) == (executions is None))
        vmids = {m["vmid"] for m in machines or []}
        _exiger(all(e["vmid_candidat"] not in vmids for e in isolees or []))
        reparties = list(isolees or [])
        for m in machines or []:
            _exiger((m["executions_candidates"] is None) == (executions is None))
            for e in m["executions_candidates"] or []:
                _exiger(e["vmid_candidat"] == m["vmid"])
                reparties.append(e)
        _exiger(len(reparties) == len(executions or []))
        _exiger({e["identite"]: e for e in reparties} == {e["identite"]: e for e in executions or []})
        s = r["synthese"]
        _verifier_repartition(s["invites"], ("machines", "templates", "indetermines"), total)
        _verifier_repartition(s["couverture_programmee"], _COUVERTURE, n)
        _verifier_repartition(s["presence_archive"], _PRESENCE, n)
        _verifier_repartition(s["anciennete"], _SEUIL, n)
        _verifier_repartition(s["executions"], _RESULTATS, None if executions is None else len(executions))
        _exiger(all(v is None or type(v) is int for v in s["archives"].values()))
        _exiger(s == _synthese(analyse, archives, executions, autres))
    except (ValueError, KeyError, TypeError, AttributeError):
        raise RuntimeError("Contrat interne de supervision des sauvegardes incohérent.") from None


def superviser_sauvegardes_proxmox(since: int, until: int, *, seuil_max_secondes: int | None = None,
                                    autoriser_activation_stockage: bool = False) -> dict:
    """Superviser une fenêtre Unix inclusive. L'accès au contenu exige un accord explicite."""
    valider_fenetre(since, until)
    if type(autoriser_activation_stockage) is not bool:
        raise ValueError("Autorisation d’activation booléenne obligatoire.")
    if seuil_max_secondes is not None and (type(seuil_max_secondes) is not int or not 0 <= seuil_max_secondes < 2**53):
        raise ValueError("Seuil en secondes entières positives ou nulles requis.")

    invites = inventaire_invites_sauvegardes_proxmox()
    taches = inventaire_taches_sauvegarde_proxmox()
    archives = inventaire_sauvegardes_proxmox(autoriser_activation_stockage=autoriser_activation_stockage)
    historique = historique_sauvegardes_proxmox(since, until)
    sources = {"invites": invites, "taches": taches, "archives": archives, "historique": historique}
    reference = _maintenant()
    analyse = analyser_sauvegardes_proxmox(invites, taches, archives, historique, reference, seuil_max_secondes)
    lignes = archives["sections"]["sauvegardes"]["ressources"]
    autres = _non_attribuees(lignes, analyse["machines"])
    resultat = {
        "statut": _qualite(sources), "activation_stockage_autorisee": autoriser_activation_stockage,
        "collectes": {k: _bilan(v) for k, v in sources.items()}, "analyse": analyse,
        "archives_non_attribuees": autres,
        "synthese": _synthese(analyse, lignes, historique["executions"], autres),
    }
    _valider_sortie(resultat, sources, reference, seuil_max_secondes, autoriser_activation_stockage)
    return resultat
