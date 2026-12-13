"""Vue courante des invités visibles, sans consultation des stockages."""

from collections import Counter, defaultdict
from datetime import datetime, timezone

from labpilot.proxmox.proxmox_http import BudgetHTTP, ErreurProxmox
from . import collecte
from .assemblage import _CLUSTER, _ERREURS
from .sauvegardes import valider_attribut
from .validation import NOEUD, indicateur, valider_vmid


_ROUTE = "/api2/json/cluster/resources?type=vm"
_MAX_OBSERVATIONS = 10_000
_OCTETS = 8 * 1024**2
_CATEGORIES = {False: "machines", True: "templates", None: "indetermines"}
_CHAMPS = {"node": "noeud", "status": "etat", "template": "template", "pool": "pool"}
_SOURCE = {"source": "proxmox", "equipement": _CLUSTER, "methode": "GET", "route": _ROUTE}
_ERREURS_ROUTE = _ERREURS - {"noeud_non_visible", "noeud_hors_ligne", "etat_noeud_inconnu"}


def _maintenant():
    return datetime.now(timezone.utc)


def _iso(instant):
    return instant.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _champ(ligne, cle):
    if cle not in ligne:
        return {"etat": "absent", "valeur": None}
    valeur = ligne[cle]
    if cle == "status" and valeur == "unknown":
        return {"etat": "non_demontre", "valeur": None}
    try:
        if cle == "template":
            valeur = indicateur(valeur)
        elif cle == "pool":
            valeur = valider_attribut("pool", valeur)
        elif cle == "node" and not NOEUD.accepte(valeur):
            raise ValueError
        elif cle == "status" and valeur not in ("running", "stopped"):
            raise ValueError
    except ValueError:
        return {"etat": "invalide", "valeur": None}
    return {"etat": "connu", "valeur": valeur}


def _resultat(examinees, groupes, diagnostics, *, erreur=None, tronque=False):
    retenues = sum(len(liste) for liste in groupes.values())
    rejetees = examinees - retenues
    if erreur:
        diagnostics[(erreur, None)] += 1
    if tronque:
        diagnostics[("limite_collecte", None)] += 1
    if erreur or (examinees and not retenues):
        statut, couverture = "indisponible", "inconnue"
    elif tronque or rejetees or any(code != "pool_absent" for code, _ in diagnostics):
        statut, couverture = "partielle", "limitee"
    else:
        statut, couverture = "complete", "complete"
    return {
        "statut": statut, "couverture": couverture, "visibilite": "visible_par_compte",
        "provenance": dict(_SOURCE),
        "observations_examinees": examinees, "observations_rejetees": rejetees, "tronque": tronque,
        **{nom: liste if statut != "indisponible" else None for nom, liste in groupes.items()},
        "diagnostics": [
            {"code": code, "nombre": nombre, **({"vmid": vmid} if vmid is not None else {})}
            for (code, vmid), nombre in sorted(diagnostics.items(), key=lambda item: (item[0][0], item[0][1] or 0))
        ],
    }


def _alias_vmid(valeur):
    """Repère uniquement les collisions possibles avec un VMID valide."""
    if type(valeur) is str:
        chiffres = valeur.strip().removeprefix("+").lstrip("0")
        if not (1 <= len(chiffres) <= 9 and chiffres.isascii() and chiffres.isdecimal()):
            return None
        candidat = int(chiffres)
    elif type(valeur) is float and valeur.is_integer():
        candidat = int(valeur)
    else:
        return None
    try:
        valider_vmid(candidat)
    except ValueError:
        return None
    return candidat


def _normaliser(lignes):
    groupes = {nom: [] for nom in _CATEGORIES.values()}
    diagnostics = Counter()
    if type(lignes) is not list:
        return _resultat(0, groupes, diagnostics, erreur="structure_invalide")

    par_vmid = defaultdict(list)
    ambigus = set()
    examinees = min(len(lignes), _MAX_OBSERVATIONS)
    for ligne in lignes[:examinees]:
        if type(ligne) is not dict:
            diagnostics[("ligne_invalide", None)] += 1
            continue
        vmid = ligne.get("vmid")
        try:
            valider_vmid(vmid)
        except ValueError:
            diagnostics[("vmid_absent" if "vmid" not in ligne else "vmid_invalide", None)] += 1
            # Un alias mal typé peut rendre une identité ambiguë, jamais la valider.
            alias = _alias_vmid(vmid)
            if alias is not None:
                ambigus.add(alias)
            continue
        if ligne.get("type") not in ("qemu", "lxc"):
            diagnostics[("type_absent" if "type" not in ligne else "type_invalide", vmid)] += 1
            ambigus.add(vmid)
            continue
        par_vmid[vmid].append({
            "vmid": vmid, "type": ligne["type"],
            **{nom: _champ(ligne, cle) for cle, nom in _CHAMPS.items()},
        })

    for vmid, observations in sorted(par_vmid.items()):
        invite = observations[0]
        if vmid in ambigus:
            diagnostics[("identite_ambigue", vmid)] += len(observations)
            continue
        if any(autre != invite for autre in observations[1:]):
            diagnostics[("observations_contradictoires", vmid)] += len(observations)
            continue
        if len(observations) > 1:
            diagnostics[("doublon_identique", vmid)] += len(observations) - 1
        for nom in _CHAMPS.values():
            etat = invite[nom]["etat"]
            if etat != "connu":
                diagnostics[(f"{nom}_{etat}", vmid)] += 1
        # Seule une valeur observée décide de la catégorie, même si le schéma
        # annonce un défaut : PVE peut omettre template en l'absence de statistiques.
        groupes[_CATEGORIES[invite["template"]["valeur"]]].append(invite)

    return _resultat(examinees, groupes, diagnostics, tronque=len(lignes) > examinees)


def _exiger(condition):
    if not condition:
        raise ValueError


def _verifier_invites(resultat, indisponible):
    vus = set()
    attendus = set()
    for modele, categorie in _CATEGORIES.items():
        liste = resultat[categorie]
        if indisponible:
            _exiger(liste is None)
            continue
        _exiger(type(liste) is list and len(liste) <= _MAX_OBSERVATIONS)
        precedent = 0
        for invite in liste:
            _exiger(type(invite) is dict and invite.keys() == {"vmid", "type", *_CHAMPS.values()})
            vmid = invite["vmid"]
            valider_vmid(vmid)
            _exiger(vmid > precedent and vmid not in vus and invite["type"] in ("qemu", "lxc"))
            precedent = vmid
            vus.add(vmid)
            for cle, nom in _CHAMPS.items():
                champ = invite[nom]
                _exiger(type(champ) is dict and champ.keys() == {"etat", "valeur"})
                etat, valeur = champ["etat"], champ["valeur"]
                if etat == "connu":
                    _exiger(type(valeur) is (bool if cle == "template" else str))
                    _exiger(_champ({cle: valeur}, cle) == champ)
                else:
                    _exiger(valeur is None and (etat in ("absent", "invalide")
                                              or (cle == "status" and etat == "non_demontre")))
                    attendus.add((f"{nom}_{etat}", vmid))
            _exiger(invite["template"]["valeur"] is modele)
    return vus, attendus


def _verifier_diagnostics(resultat, vus, attendus, recul):
    diagnostics = resultat["diagnostics"]
    _exiger(type(diagnostics) is list)
    if recul:
        attendus.add(("recul_horloge", 0))
    if resultat["tronque"]:
        attendus.add(("limite_collecte", 0))
    erreur = False
    rejets = 0
    precedent = ("", 0)
    types_invalides, ambigus, contradictions = set(), set(), set()
    alias_possibles = 0
    for diagnostic in diagnostics:
        _exiger(type(diagnostic) is dict)
        code, nombre = diagnostic["code"], diagnostic["nombre"]
        _exiger(type(code) is str and type(nombre) is int and nombre > 0)
        vmid = diagnostic.get("vmid", 0)
        if "vmid" in diagnostic:
            valider_vmid(vmid)
        _exiger(diagnostic.keys() == ({"code", "nombre", "vmid"} if vmid else {"code", "nombre"}))
        cle = (code, vmid)
        _exiger(cle > precedent)
        precedent = cle
        if cle in attendus:
            _exiger(nombre == 1)
            attendus.remove(cle)
            continue
        if code in _ERREURS_ROUTE:
            _exiger(not erreur and not vmid and nombre == 1 and resultat["observations_examinees"] == 0)
            erreur = True
            continue
        if code in ("ligne_invalide", "vmid_absent", "vmid_invalide"):
            _exiger(not vmid)
            if code == "vmid_invalide":
                alias_possibles = nombre
        elif code == "doublon_identique":
            _exiger(vmid in vus)
        else:
            _exiger(vmid and vmid not in vus)
            if code in ("type_absent", "type_invalide"):
                types_invalides.add(vmid)
            elif code == "identite_ambigue":
                ambigus.add(vmid)
            else:
                _exiger(code == "observations_contradictoires" and nombre >= 2)
                contradictions.add(vmid)
        rejets += nombre
    _exiger(not attendus and rejets == resultat["observations_rejetees"])
    _exiger(not contradictions.intersection(ambigus | types_invalides))
    _exiger(len(ambigus - types_invalides) <= alias_possibles)
    return erreur


def _valider_resultat(r):
    """Une violation locale interrompt la restitution sans imputer l'erreur à PVE."""
    try:
        _exiger(type(r) is dict and r.keys() == {
            "statut", "couverture", "visibilite", "provenance", "observations_examinees",
            "observations_rejetees", "tronque", "diagnostics", *_CATEGORIES.values(),
        })
        _exiger(r["visibilite"] == "visible_par_compte")
        source = r["provenance"]
        _exiger(type(source) is dict)
        debut, fin = source["debut_collecte_utc"], source["fin_collecte_utc"]
        for date in (debut, fin):
            _exiger(type(date) is str and len(date) == 27 and date.endswith("Z"))
            _exiger(_iso(datetime.fromisoformat(date[:-1] + "+00:00")) == date)
        _exiger(source == dict(_SOURCE, debut_collecte_utc=debut, fin_collecte_utc=fin))
        n, rejets = r["observations_examinees"], r["observations_rejetees"]
        _exiger(type(n) is int and type(rejets) is int and 0 <= rejets <= n <= _MAX_OBSERVATIONS)
        _exiger(type(r["tronque"]) is bool and (not r["tronque"] or n == _MAX_OBSERVATIONS))
        vus, attendus = _verifier_invites(r, r["statut"] == "indisponible")
        _exiger(len(vus) + rejets == n)
        erreur = _verifier_diagnostics(r, vus, attendus, fin < debut)
        if erreur or (n and not vus):
            qualite = ("indisponible", "inconnue")
        elif any(d["code"] != "pool_absent" for d in r["diagnostics"]):
            qualite = ("partielle", "limitee")
        else:
            qualite = ("complete", "complete")
        _exiger((r["statut"], r["couverture"]) == qualite)
    except (KeyError, ValueError, TypeError, OverflowError):
        raise RuntimeError("Contrat interne de l’inventaire des invités incohérent.") from None


def inventaire_invites_sauvegardes_proxmox() -> dict:
    """Inventaire ponctuel VM et CT. Le VMID ne prouve aucune continuité historique."""
    debut = _maintenant()
    budget = BudgetHTTP(par_reponse=_OCTETS, total=_OCTETS, secondes=10)
    try:
        lignes = collecte._transport().lire_donnees(_ROUTE, methode="GET", budget=budget)
    except ErreurProxmox as erreur:
        code = erreur.code if erreur.code in _ERREURS_ROUTE else "structure_invalide"
        resultat = _resultat(0, {nom: [] for nom in _CATEGORIES.values()}, Counter(), erreur=code)
    else:
        resultat = _normaliser(lignes)
    fin = _maintenant()
    resultat["provenance"].update(debut_collecte_utc=_iso(debut), fin_collecte_utc=_iso(fin))
    if fin < debut:
        resultat["diagnostics"].append({"code": "recul_horloge", "nombre": 1})
        resultat["diagnostics"].sort(key=lambda d: d["code"])
        if resultat["statut"] == "complete":
            resultat.update(statut="partielle", couverture="limitee")
    _valider_resultat(resultat)
    return resultat
