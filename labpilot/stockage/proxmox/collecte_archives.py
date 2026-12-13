"""Plan séquentiel des GET. Seule une autorisation explicite ouvre la phase de contenu."""

from collections import Counter

from labpilot.proxmox.proxmox_http import BudgetHTTP, ErreurProxmox
from . import assemblage, collecte
from .archives import Destination, normaliser
from .assemblage_archives import Bilan, assembler
from .validation import NOEUD


_MAX_NOEUDS = 256
_MAX_REQUETES = 32
_PAR_DESTINATION = 2_000
_MAX_ARCHIVES = 10_000
_TECHNIQUES = {"connexion", "delai_depasse"}
_TERMINALES = {"authentification", "tls", "redirection"}


def _noeuds(lignes, bilan):
    if type(lignes) is not list:
        bilan.decouverte.add("structure_invalide")
        return {}
    if len(lignes) > _MAX_NOEUDS:
        bilan.decouverte.add("limite_collecte")
        return {}
    valides = [r for r in lignes if type(r) is dict and NOEUD.accepte(r.get("node"))]
    comptes = Counter(r["node"] for r in valides)
    if len(valides) != len(lignes):
        bilan.decouverte.add("structure_invalide")
    etats = {}
    for ligne in valides:
        nom = ligne["node"]
        if comptes[nom] != 1:
            bilan.decouverte.add("identifiant_duplique")
            etats[nom] = "etat_noeud_inconnu"
        else:
            statut = ligne.get("status")
            etats[nom] = None if statut == "online" else (
                "noeud_hors_ligne" if statut == "offline" else "etat_noeud_inconnu"
            )
    return etats


def _plan(stockages, noeuds, autorisation, bilan):
    for ressource in stockages:
        attrs = {k: v["valeur"] for k, v in ressource["attributs"].items()}
        contenus = attrs["contenus_autorises"]
        if contenus is not None and "backup" not in contenus:
            continue
        cible = Destination(ressource["identite"]["identifiant_natif"], attrs["type_stockage"],
                            attrs["partage"], ressource["etat_administratif"]["valeur"])
        bilan.destinations.append(cible)
        restrictions = attrs["noeuds_autorises"]
        if cible.partage is None:
            cible.causes.add("partage_indetermine")
        refus = None
        if None in (contenus, restrictions, cible.activation, cible.type_stockage):
            refus = "configuration_incomplete"
        elif cible.activation == "desactive":
            refus = "stockage_desactive"
        elif not autorisation:
            refus = "activation_non_autorisee"
        if refus:
            cible.causes.add(refus)
        # Aucune extension du périmètre si la liste des nœuds est illisible.
        noms = (restrictions or noeuds) if restrictions is not None else ()
        if not noms:
            cible.causes.add("aucun_noeud")
        for nom in sorted(noms):
            cible.consultations[nom] = noeuds.get(nom, "noeud_non_visible") or refus


def _consulter(client, budget, bilan):
    appels = 0
    restants = _MAX_ARCHIVES
    arret = None
    for cible in bilan.destinations:
        tentatives = 0
        succes = False
        fin_partage = None
        for noeud, motif in cible.consultations.items():
            if motif:
                if cible.partage is not True:
                    cible.causes.add(motif)
                continue
            if cible.partage is True and fin_partage:
                cible.consultations[noeud] = fin_partage
                continue
            if arret or appels >= _MAX_REQUETES or not restants:
                motif = arret or "limite_collecte"
                cible.consultations[noeud] = motif
                cible.causes.add(motif)
                continue
            try:
                budget.delai()
                appels += 1
                tentatives += 1
                chemin = f"/api2/json/nodes/{noeud}/storage/{cible.stockage}/content?content=backup"
                lignes = client.lire_donnees(chemin, methode="GET", budget=budget)
                if type(lignes) is not list:
                    raise ErreurProxmox("structure_invalide")
            except ErreurProxmox as erreur:
                code = erreur.code
                cible.consultations[noeud] = code
                cible.causes.add(code)
                if code in _TERMINALES:
                    arret = "collecte_interrompue"
                if code not in _TECHNIQUES:
                    fin_partage = "repli_interdit"
                elif tentatives >= 2:
                    fin_partage = "repli_epuise"
                continue

            succes = True
            fin_partage = "partage_deja_consulte"
            bilan.reponses += 1
            plafond = min(_PAR_DESTINATION, restants)
            # Les lignes rejetées consomment aussi le budget de traitement.
            restants -= min(len(lignes), plafond)
            archives, rejets, causes = normaliser(lignes, cible, noeud, plafond)
            bilan.archives.extend((cible, archive) for archive in archives)
            bilan.rejets_archives += rejets
            bilan.contenu.update(causes)
            if not lignes:
                motif = "aucune_archive_visible"
            elif causes or rejets or any(a.causes for a in archives):
                motif = "consultation_partielle"
            else:
                motif = "consulte"
            cible.consultations[noeud] = motif
            if motif != "consulte":
                cible.causes.add(motif)

        if not succes and not cible.causes:
            cible.causes.add("aucun_noeud")
        if cible.causes - {"aucune_archive_visible"}:
            bilan.contenu.add("consultation_partielle")
    if not appels:
        bilan.contenu.add("contenu_non_interroge")


def inventaire_sauvegardes_proxmox(autoriser_activation_stockage: bool = False) -> dict:
    """Découvre les destinations. Les GET de contenu peuvent activer un stockage côté PVE."""
    if type(autoriser_activation_stockage) is not bool:
        raise ValueError("Autorisation d'activation booléenne obligatoire.")
    budget = BudgetHTTP(par_reponse=8 * 1024**2, total=32 * 1024**2, secondes=60)
    bilan = Bilan()
    try:
        client = collecte._transport()
        budget.delai()
        lignes = client.lire_donnees("/api2/json/storage", methode="GET", budget=budget)
    except ErreurProxmox as erreur:
        bilan.decouverte.add(erreur.code)
        return assembler(bilan)

    inventaire = assemblage.assembler(None, lignes)
    section = inventaire["sections"]["stockages"]
    bilan.rejets_destinations = section["nombre_rejets"]
    if any(d["code"] == "identifiant_duplique" for d in inventaire["diagnostics"]):
        bilan.decouverte.add("identifiant_duplique")
    if section["ressources"] is None:
        bilan.decouverte.update(d["code"] for d in inventaire["diagnostics"] if d["code"] in assemblage._ERREURS)
        return assembler(bilan)
    bilan.configurations_lues = True
    if section["couverture"] != "complete":
        bilan.decouverte.add("decouverte_incomplete")
    try:
        budget.delai()
        noeuds = _noeuds(client.lire_donnees("/api2/json/nodes", methode="GET", budget=budget), bilan)
    except ErreurProxmox as erreur:
        noeuds = {}
        bilan.decouverte.add(erreur.code)
    if bilan.decouverte:
        bilan.contenu.add("decouverte_incomplete")
    _plan(section["ressources"], noeuds, autoriser_activation_stockage, bilan)
    if autoriser_activation_stockage:
        _consulter(client, budget, bilan)
        if budget.expire():
            bilan.contenu.add("limite_collecte")
    else:
        bilan.contenu.add("contenu_non_interroge")
    return assembler(bilan)
