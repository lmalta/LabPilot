"""Contrôle local du résultat de collecte, avant restitution."""

from collections import Counter
from datetime import datetime

from .assemblage import _CLUSTER, _ERREURS
from .historique import (
    MIO, NOEUDS, OBSERVATIONS, PAGE, PAGES, REQUETES, exploitabilite, valider_fenetre, verifier_execution,
)
from .validation import NOEUD


_HTTP = _ERREURS - {"noeud_non_visible", "noeud_hors_ligne", "etat_noeud_inconnu"}
_DIAGNOSTICS = _HTTP | {
    "noeud_duplique", "noeud_hors_ligne", "etat_noeud_inconnu", "collecte_interrompue",
    "observation_invalide", "identite_ambigue", "doublon", "resultat_indetermine",
}
_LIMITES = {"temps", "octets", "requetes", "observations", "pages", "taille_page"}
_COMPTES = {"requetes", "pages", "examinees", "rejetees"}


def _exiger(condition):
    if not condition:
        raise ValueError


def _codes(liste, permis):
    _exiger(type(liste) is list and liste == sorted(set(liste)) and set(liste) <= permis)
    return set(liste)


def _provenance(source, diagnostics):
    debut, fin = source["debut_collecte_utc"], source["fin_collecte_utc"]
    for date in (debut, fin):
        _exiger(type(date) is str and len(date) == 27 and date.endswith("Z"))
        _exiger(datetime.fromisoformat(date[:-1]).isoformat(timespec="microseconds") + "Z" == date)
    _exiger(source == {
        "source": "proxmox", "equipement": _CLUSTER, "methode": "GET",
        "route": "/api2/json/nodes/{node}/tasks", "debut_collecte_utc": debut, "fin_collecte_utc": fin,
    })
    _exiger(("recul_horloge" in diagnostics) == (fin < debut))


def _noeud(n, retenues, indetermine):
    _exiger(type(n) is dict and n.keys() == _COMPTES | {"couverture", "diagnostics", "limites", "exploitabilite"})
    _exiger(all(type(n[k]) is int and n[k] >= 0 for k in _COMPTES))
    pages, appels, total = n["pages"], n["requetes"], n["examinees"]
    _exiger(pages <= appels <= min(PAGES, pages + 1))
    _exiger((pages - 1) * PAGE <= total <= pages * PAGE and total == retenues + n["rejetees"])
    diagnostics = _codes(n["diagnostics"], _DIAGNOSTICS)
    limites = _codes(n["limites"], _LIMITES)
    _exiger(bool(diagnostics & _HTTP) == (appels > pages))
    _exiger(len(diagnostics & _HTTP) <= 1)
    if diagnostics & {"noeud_duplique", "noeud_hors_ligne", "etat_noeud_inconnu"}:
        _exiger(not appels and not limites and len(diagnostics) == 1)
    _exiger(("resultat_indetermine" in diagnostics) == indetermine)
    _exiger(bool(diagnostics & {"observation_invalide", "identite_ambigue", "doublon"}) == bool(n["rejetees"]))
    _exiger("doublon" not in diagnostics or retenues)
    _exiger("identite_ambigue" not in diagnostics or n["rejetees"] >= 2)
    if not appels:
        _exiger(limites or diagnostics)
    if total == pages * PAGE:
        _exiger(limites or diagnostics & (_HTTP | {"collecte_interrompue", "noeud_duplique",
                                                 "noeud_hors_ligne", "etat_noeud_inconnu"}))
    else:
        _exiger(not limites and appels == pages)
    _exiger("pages" not in limites or pages == PAGES)
    _exiger(n["exploitabilite"] == exploitabilite(pages, total, n["rejetees"]))
    indisponible = not pages or (total and not retenues)
    attendu = "inconnue" if indisponible else ("limitee" if diagnostics or limites else "complete")
    _exiger(n["couverture"] == attendu)
    return limites


def _verifier(r):
    _exiger(type(r) is dict and r.keys() == {
        "provenance", "fenetre", "visibilite", "statut", "couverture", "noeuds",
        "compteurs", "executions", "diagnostics", "limites", "exploitabilite",
    })
    _exiger(r["visibilite"] == "compte_et_retention")
    diagnostics = _codes(r["diagnostics"], _HTTP | {"recul_horloge", "aucun_noeud_visible"})
    limites = _codes(r["limites"], _LIMITES | {"noeuds", "temps_decouverte", "octets_decouverte"})
    _provenance(r["provenance"], diagnostics)
    fenetre = r["fenetre"]
    _exiger(type(fenetre) is dict and fenetre.keys() == {"since", "until"})
    valider_fenetre(**fenetre)
    noeuds, c = r["noeuds"], r["compteurs"]
    _exiger(type(noeuds) is dict and len(noeuds) <= NOEUDS)
    _exiger(type(c) is dict and c.keys() == _COMPTES | {
        "requetes_decouverte", "octets_decouverte", "octets_historique",
    })
    _exiger(all(type(v) is int and v >= 0 for v in c.values()))
    _exiger(c["requetes_decouverte"] <= 1 and c["octets_decouverte"] <= 8 * MIO)
    _exiger(c["requetes"] <= REQUETES and c["octets_historique"] <= 32 * MIO)
    _exiger(not noeuds or c["requetes_decouverte"] == 1)
    _exiger(not c["octets_decouverte"] or c["requetes_decouverte"])
    _exiger(not c["octets_historique"] or c["requetes"])
    _exiger(len(diagnostics - {"recul_horloge"}) <= 1)
    if noeuds:
        _exiger(diagnostics <= {"structure_invalide", "recul_horloge"})
    _exiger(bool(limites & {"temps_decouverte", "octets_decouverte"}) == ("limite_collecte" in diagnostics))
    _exiger(noeuds or diagnostics - {"recul_horloge"})
    _exiger("requetes" not in limites or c["requetes"] == REQUETES)
    _exiger("observations" not in limites or c["examinees"] == OBSERVATIONS)
    executions = r["executions"]
    _exiger(r["exploitabilite"] == exploitabilite(c["pages"], c["examinees"], c["rejetees"]))
    indisponible = not c["pages"] or (c["examinees"] > 0 and c["examinees"] == c["rejetees"])
    if indisponible:
        _exiger(executions is None)
        executions = []
    _exiger(type(executions) is list and len(executions) <= OBSERVATIONS)
    retenues, indetermines, vus = Counter(), set(), set()
    precedent = ("", "")
    for e in executions:
        verifier_execution(e, **fenetre)
        _exiger(e["noeud"] in noeuds and e["identite"] not in vus)
        _exiger((e["noeud"], e["identite"]) > precedent)
        precedent = (e["noeud"], e["identite"])
        vus.add(e["identite"])
        retenues[e["noeud"]] += 1
        if e["resultat"] == "indeterminee":
            indetermines.add(e["noeud"])
    locales = set()
    for nom, n in noeuds.items():
        _exiger(NOEUD.accepte(nom))
        locales.update(_noeud(n, retenues[nom], nom in indetermines))
    _exiger(locales <= limites and limites - locales <= {"temps", "noeuds", "temps_decouverte", "octets_decouverte"})
    _exiger(all(c[k] == sum(n[k] for n in noeuds.values()) for k in _COMPTES))
    if indisponible:
        qualite = ("indisponible", "inconnue")
    elif limites or diagnostics or any(n["couverture"] != "complete" for n in noeuds.values()):
        qualite = ("partielle", "limitee")
    else:
        qualite = ("complete", "complete")
    _exiger((r["statut"], r["couverture"]) == qualite)


def valider_resultat(resultat):
    try:
        _verifier(resultat)
    except (ValueError, KeyError, TypeError, OverflowError):
        raise RuntimeError("Contrat interne de l’historique Proxmox incohérent.") from None
