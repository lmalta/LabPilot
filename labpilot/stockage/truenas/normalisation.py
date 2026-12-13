"""Adaptation 25.10. Chaque valeur est indépendante, sauf contradiction démontrée."""

from collections import Counter
from dataclasses import dataclass, field

from .validation import compression, date_utc, empreinte, entier, identifiant, propriete, quota, ratio


TOTAL = "capacite_totale_octets"
UTILISE = "capacite_utilisee_octets"
LIBRE = "capacite_disponible_octets"
PROVISION = "capacite_provisionnee_octets"
SANS_OBJET = object()
ETATS_ZFS = {"ONLINE", "OFFLINE", "DEGRADED", "FAULTED", "UNAVAIL", "REMOVED", "AVAIL", "INUSE",
             "SUSPENDED", "CANT_OPEN", "CLOSED"}
ETATS_SCRUB = {"SCANNING", "PAUSED", "FINISHED", "CANCELED", "CANCELLED"}
ETATS_REPLICATION = {"PENDING", "WAITING", "RUNNING", "FINISHED", "ERROR", "HOLD", "DISABLED"}
_CLASSES = ("data", "log", "cache", "spare", "special", "dedup")
_VDEVS = {"DISK", "FILE", "MIRROR", "RAIDZ", "RAIDZ1", "RAIDZ2", "RAIDZ3", "DRAID", "DRAID1",
          "DRAID2", "DRAID3", "SPARE", "REPLACING", "STRIPE"}
_MAX_VDEVS = 256


@dataclass
class Observation:
    cle: str
    valeurs: dict
    parent: tuple[str, str] | None = None
    causes: set = field(default_factory=set)


@dataclass
class Lot:
    lignes: list = field(default_factory=list)
    rejets: int = 0
    causes: set = field(default_factory=set)
    erreur: str | None = None


def _choix(valeur, choix):
    return valeur if type(valeur) is str and valeur in choix else None


def _actif(ligne):
    valeur = ligne.get("enabled")
    if type(valeur) is bool:
        return "active" if valeur else "desactive"
    return None


def _pool(ligne, cle):
    etat = _choix(ligne.get("status"), ETATS_ZFS)
    sain, alerte = ligne.get("healthy"), ligne.get("warning")
    sante = None
    if etat in ("FAULTED", "SUSPENDED", "CANT_OPEN"):
        sante = "critique"
    elif etat in ("OFFLINE", "UNAVAIL", "REMOVED"):
        sante = "hors_ligne"
    elif etat == "DEGRADED" or sain is False or alerte is True:
        sante = "degrade"
    elif etat == "ONLINE" and sain is True and alerte is False:
        sante = "sain"
    total, utilise, libre = (entier(ligne.get(nom)) for nom in ("size", "allocated", "free"))
    observation = Observation(cle, {"etat_natif": etat, "sante": sante, TOTAL: total, UTILISE: utilise, LIBRE: libre})
    if total is not None:
        conflits = {nom for nom in (UTILISE, LIBRE) if observation.valeurs[nom] is not None
                     and observation.valeurs[nom] > total}
        if not conflits and utilise is not None and libre is not None and utilise + libre > total:
            conflits = {UTILISE, LIBRE}
        if conflits:
            observation.causes.add("capacites_incoherentes")
            observation.valeurs.update(dict.fromkeys(conflits | {TOTAL}))
    return observation


def _topologie(topologie, pool, lot, disques):
    if type(topologie) is not dict:
        lot.causes.add("topologie_inconnue")
        return
    if not topologie.get("data") or any(k not in _CLASSES and v for k, v in topologie.items()):
        lot.causes.add("topologie_inconnue")
    pile = []
    for classe in _CLASSES:
        racines = topologie.get(classe, [])
        if type(racines) is not list:
            lot.rejets += 1
            continue
        pile.append((racines, "pools", pool, classe, 0))
    while pile:
        enfants, section, parent, classe, profondeur = pile.pop()
        if profondeur > 8 or len(enfants) + len(lot.lignes) + lot.rejets > _MAX_VDEVS:
            lot.causes.add("limite_collecte")
            continue
        for index, noeud in enumerate(enfants):
            if type(noeud) is not dict:
                lot.rejets += 1
                continue
            cle = f"{parent}.{classe}.{index}" if profondeur == 0 else f"{parent}.{index}"
            etat = _choix(noeud.get("status"), ETATS_ZFS)
            genre = _choix(noeud.get("type"), _VDEVS)
            if genre is None or (genre == "DISK" and not (
                type(noeud.get("disk")) is str and noeud["disk"].strip()
            )):
                lot.causes.add("topologie_inconnue")
            lot.lignes.append(Observation(cle, {"type_vdev": genre, "classe_vdev": classe, "etat_natif": etat},
                                          (section, parent)))
            if genre == "DISK" and type(noeud.get("disk")) is str and noeud["disk"]:
                nom = noeud["disk"]
                disques[nom] = None if nom in disques else (cle, etat)
            suite = noeud.get("children", [])
            if type(suite) is not list or (not suite and genre in _VDEVS - {"DISK", "FILE"}):
                lot.causes.add("topologie_inconnue")
            elif suite:
                pile.append((suite, "vdevs", cle, classe, profondeur + 1))


def _scrub(scan, cle):
    champs = ("etat_natif", "debut_utc", "fin_utc", "nombre_erreurs")
    if scan is None or (type(scan) is dict and scan.get("function") in ("RESILVER", "NONE", None)
                        and "function" in scan):
        return Observation(cle, dict.fromkeys(champs, SANS_OBJET), ("pools", cle))
    if type(scan) is not dict or scan.get("function") != "SCRUB":
        return Observation(cle, dict.fromkeys(champs), ("pools", cle))
    etat = _choix(scan.get("state"), ETATS_SCRUB)
    debut = date_utc(scan.get("start_time"))
    fin = SANS_OBJET if etat in ("SCANNING", "PAUSED") else date_utc(scan.get("end_time"))
    if debut and type(fin) is str and fin < debut:
        debut = fin = None
    return Observation(cle, {"etat_natif": etat, "debut_utc": debut, "fin_utc": fin,
                             "nombre_erreurs": entier(scan.get("errors"))}, ("pools", cle))


def _dataset(ligne, cle, parent):
    valeurs = {UTILISE: propriete(ligne.get("used")), "compression": compression(ligne.get("compression")),
               "ratio_compression_rapporte": ratio(ligne.get("compressratio"))}
    if ligne["type"] == "VOLUME":
        valeurs[PROVISION] = propriete(ligne.get("volsize"))
    else:
        valeurs.update({LIBRE: propriete(ligne.get("available")), "quota_octets": quota(ligne.get("quota")),
                        "quota_reference_octets": quota(ligne.get("refquota"))})
    return Observation(cle, valeurs, parent)


def _replication(ligne, cle):
    bilan = ligne.get("state")
    bilan = bilan if type(bilan) is dict else {}
    etat = _choix(bilan.get("state"), ETATS_REPLICATION)
    date = date_utc(bilan.get("datetime"))
    if date is None and etat in ("PENDING", "DISABLED") and bilan.get("datetime") is None:
        date = SANS_OBJET
    return Observation(cle, {"etat_administratif": _actif(ligne), "etat_natif": etat, "date_etat_utc": date})


def _uniques(lignes, sections, lots, champ, convertir, limite):
    candidats = []
    for ligne in lignes[:limite]:
        try:
            if type(ligne) is not dict:
                raise ValueError
            candidats.append((convertir(ligne.get(champ)), ligne))
        except ValueError:
            for section in sections:
                lots[section].rejets += 1
    effectifs = Counter(cle for cle, _ in candidats)
    # La sentinelle peut invalider une identité déjà vue, sans devenir une ressource.
    if len(lignes) > limite and type(lignes[limite]) is dict:
        try:
            effectifs[convertir(lignes[limite].get(champ))] += 1
        except ValueError:
            pass
    for cle, ligne in candidats:
        if effectifs[cle] != 1:
            for section in sections:
                lots[section].rejets += 1
                lots[section].causes.add("identifiant_duplique")
        else:
            yield cle, ligne


class Adaptateur2510:
    def __init__(self):
        self.pools = {}
        self.disques = {}
        self.datasets = {}

    def integrer(self, lecture, lignes, lots):
        sections = lecture.sections
        section = sections[0]
        if type(lignes) is not list:
            for nom in sections:
                lots[nom].erreur = "structure_invalide"
            return
        if len(lignes) > lecture.limite:
            for nom in sections:
                lots[nom].causes.add("limite_collecte")
        champ = "name" if section == "disques" else "id"
        convertir = empreinte if section in ("disques", "datasets", "snapshots") else identifiant
        for cle, ligne in _uniques(lignes, sections, lots, champ, convertir, lecture.limite):
            if section == "pools":
                lots["pools"].lignes.append(_pool(ligne, cle))
                nom = ligne.get("name")
                if type(nom) is str and nom:
                    self.pools[nom] = None if nom in self.pools else ("pools", cle)
                _topologie(ligne.get("topology"), cle, lots["vdevs"], self.disques)
                lots["scrubs"].lignes.append(_scrub(ligne.get("scan", {}), cle))
            elif section == "disques":
                topo = lots["vdevs"]
                complete = not (topo.erreur or topo.causes or topo.rejets)
                ref = self.disques.get(ligne["name"]) if complete else None
                valeurs = {TOTAL: entier(ligne.get("size")), "type_disque": _choix(ligne.get("type"), {"HDD", "SSD"}),
                           "etat_natif": ref[1] if ref else None}
                lots[section].lignes.append(Observation(cle, valeurs, ("vdevs", ref[0]) if ref else None))
            elif section == "datasets":
                cible = {"FILESYSTEM": "datasets", "VOLUME": "zvols"}.get(
                    _choix(ligne.get("type"), {"FILESYSTEM", "VOLUME"}))
                if not cible:
                    for nom in sections:
                        lots[nom].rejets += 1
                    continue
                self.datasets[ligne["id"]] = (cible, cle)
                pool = ligne.get("pool")
                parent = self.pools.get(pool) if type(pool) is str and ligne["id"].split("/")[0] == pool else None
                lots[cible].lignes.append(_dataset(ligne, cle, parent))
            elif section == "snapshots":
                props = ligne.get("properties")
                utilise = propriete(props.get("used")) if type(props) is dict else None
                nom = ligne.get("dataset")
                parent = self.datasets.get(nom) if type(nom) is str and ligne["id"].startswith(nom + "@") else None
                lots[section].lignes.append(Observation(cle, {UTILISE: utilise}, parent))
            elif section == "taches_scrub":
                pool = ligne.get("pool")
                parent = ("pools", str(pool)) if type(pool) is int and ("pools", str(pool)) in self.pools.values() else None
                lots[section].lignes.append(Observation(cle, {"etat_administratif": _actif(ligne)}, parent))
            else:
                lots[section].lignes.append(_replication(ligne, cle))
