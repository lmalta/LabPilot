"""Historique visible via les seules listes de tâches PVE."""

from collections import Counter
from datetime import datetime, timezone

from labpilot.proxmox.proxmox_http import BudgetHTTP, ErreurProxmox
from . import collecte
from .assemblage import _CLUSTER
from .historique import MIO, NOEUDS, OBSERVATIONS, PAGE, PAGES, REQUETES, Suivi, exploitabilite, valider_fenetre
from .validation import NOEUD
from .validation_historique import valider_resultat


def _maintenant():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _decouvrir(lignes, diagnostics, limites):
    if type(lignes) is not list:
        diagnostics.add("structure_invalide")
        return {}
    if len(lignes) > NOEUDS:
        limites.add("noeuds")
    valides = [r for r in lignes[:NOEUDS] if type(r) is dict and NOEUD.accepte(r.get("node"))]
    if len(valides) != min(len(lignes), NOEUDS):
        diagnostics.add("structure_invalide")
    if not lignes:
        diagnostics.add("aucun_noeud_visible")
    comptes = Counter(r["node"] for r in valides)
    suivis = {}
    for ligne in valides:
        nom = ligne["node"]
        suivi = suivis[nom] = Suivi()
        if comptes[nom] > 1:
            suivi.diagnostics.add("noeud_duplique")
        elif ligne.get("status") != "online":
            suivi.diagnostics.add("noeud_hors_ligne" if ligne.get("status") == "offline"
                                  else "etat_noeud_inconnu")
    return suivis


def _pages(client, budget, suivis, since, until):
    actifs = sorted(n for n, s in suivis.items() if not s.diagnostics)
    requetes = examinees = 0
    arret = False
    for page in range(PAGES):
        suivants = []
        for nom in actifs:
            suivi = suivis[nom]
            if requetes >= REQUETES:
                suivi.limites.add("requetes")
            if examinees >= OBSERVATIONS:
                suivi.limites.add("observations")
            if budget.expire():
                suivi.limites.add("temps")
            if not budget.restant:
                suivi.limites.add("octets")
            if arret:
                suivi.diagnostics.add("collecte_interrompue")
            if suivi.limites or arret:
                continue
            route = (f"/api2/json/nodes/{nom}/tasks?typefilter=vzdump&source=all"
                     f"&start={page * PAGE}&limit={PAGE}&since={since}&until={until}")
            suivi.requetes += 1
            requetes += 1
            try:
                lignes = client.lire_donnees(route, methode="GET", budget=budget)
            except ErreurProxmox as erreur:
                suivi.diagnostics.add(erreur.code)
                if erreur.code == "limite_collecte":
                    suivi.limites.add("temps" if budget.expire() else "octets")
                arret = erreur.code in ("tls", "authentification", "redirection")
                continue
            if type(lignes) is not list:
                suivi.diagnostics.add("structure_invalide")
                continue
            suivi.examiner(lignes, nom, since, until)
            examinees += min(PAGE, len(lignes))
            if len(lignes) > PAGE:
                suivi.limites.add("taille_page")
            elif len(lignes) == PAGE:
                if page + 1 == PAGES:
                    suivi.limites.add("pages")
                else:
                    suivants.append(nom)
        actifs = suivants
        if not actifs:
            break


def _assembler(debut, since, until, suivis, decouverte, budget, appels, diagnostics, limites):
    noeuds, executions = {}, []
    for nom, suivi in sorted(suivis.items()):
        retenues = suivi.retenir()
        executions.extend(retenues)
        rejetees = suivi.examinees - len(retenues)
        etat = exploitabilite(suivi.pages, suivi.examinees, rejetees)
        couverture = "complete"
        if etat in ("aucune_page", "tout_rejete"):
            couverture = "inconnue"
        elif suivi.limites or suivi.diagnostics:
            couverture = "limitee"
        noeuds[nom] = {
            "couverture": couverture, "requetes": suivi.requetes, "pages": suivi.pages,
            "examinees": suivi.examinees, "rejetees": rejetees, "exploitabilite": etat,
            "diagnostics": sorted(suivi.diagnostics), "limites": sorted(suivi.limites),
        }
        limites.update(suivi.limites)
    compteurs = {k: sum(n[k] for n in noeuds.values()) for k in ("requetes", "pages", "examinees", "rejetees")}
    compteurs.update(requetes_decouverte=appels, octets_decouverte=8 * MIO - decouverte.restant,
                     octets_historique=32 * MIO - budget.restant)
    fin = _maintenant()
    if fin < debut:
        diagnostics.add("recul_horloge")
    if budget.expire():
        limites.add("temps")
    etat = exploitabilite(compteurs["pages"], compteurs["examinees"], compteurs["rejetees"])
    if etat in ("aucune_page", "tout_rejete"):
        statut, couverture = "indisponible", "inconnue"
    elif diagnostics or limites or any(n["couverture"] != "complete" for n in noeuds.values()):
        statut, couverture = "partielle", "limitee"
    else:
        statut, couverture = "complete", "complete"
    resultat = {
        "provenance": {"source": "proxmox", "equipement": _CLUSTER, "methode": "GET",
                       "route": "/api2/json/nodes/{node}/tasks", "debut_collecte_utc": debut,
                       "fin_collecte_utc": fin},
        "fenetre": {"since": since, "until": until}, "visibilite": "compte_et_retention",
        "statut": statut, "couverture": couverture, "noeuds": noeuds, "compteurs": compteurs,
        "exploitabilite": etat, "executions": executions if statut != "indisponible" else None,
        "diagnostics": sorted(diagnostics), "limites": sorted(limites),
    }
    valider_resultat(resultat)
    return resultat


def historique_sauvegardes_proxmox(since: int, until: int) -> dict:
    """Liste les exécutions vzdump débutées dans l'intervalle Unix inclusif."""
    valider_fenetre(since, until)
    debut = _maintenant()
    budget = BudgetHTTP(par_reponse=8 * MIO, total=32 * MIO, secondes=60)
    decouverte = BudgetHTTP(par_reponse=8 * MIO, total=8 * MIO, secondes=10)
    decouverte.fin = min(decouverte.fin, budget.fin)
    diagnostics, limites = set(), set()
    suivis = {}
    appels = 0
    try:
        client = collecte._transport()
        decouverte.delai()
        appels = 1
        lignes = client.lire_donnees("/api2/json/nodes", methode="GET", budget=decouverte)
    except ErreurProxmox as erreur:
        diagnostics.add(erreur.code)
        if erreur.code == "limite_collecte":
            limites.add("temps_decouverte" if decouverte.expire() else "octets_decouverte")
    else:
        suivis = _decouvrir(lignes, diagnostics, limites)
        _pages(client, budget, suivis, since, until)
    return _assembler(debut, since, until, suivis, decouverte, budget, appels, diagnostics, limites)
