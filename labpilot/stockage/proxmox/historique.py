"""Projection des tâches vzdump, sans conservation de l'UPID ni du texte de statut."""

from collections import defaultdict
from dataclasses import dataclass, field
from hashlib import sha256
import re

from .assemblage import _CLUSTER
from .validation import valider_vmid


_UPID = re.compile(
    r"UPID:([A-Za-z0-9-]+):[0-9A-Fa-f]{8}:[0-9A-Fa-f]{8,9}:([0-9A-Fa-f]{8}):"
    r"vzdump:([^:\s/]*):[^:\s/]+:"
)
PAGE = 100
PAGES = 5
REQUETES = 32
OBSERVATIONS = PAGE * REQUETES
NOEUDS = 256
MIO = 1024**2


def unix(valeur):
    return type(valeur) is int and 0 <= valeur < 2**53


def valider_fenetre(since, until):
    if not (unix(since) and unix(until) and since <= until):
        raise ValueError("Fenêtre Unix de collecte invalide.")


def exploitabilite(pages, examinees, rejetees):
    if not pages:
        return "aucune_page"
    if not examinees:
        return "vide"
    return "tout_rejete" if rejetees == examinees else "exploitable"


def _resultat(statut, fin):
    # UPID::read_status peut renvoyer une erreur de lecture à la place du résultat.
    if (type(statut) is not str or not statut.strip()
            or statut.strip().lower() in ("unexpected status", "0", "unknown")):
        return "indeterminee", "statut_inconnu"
    if statut.startswith("unable to get last line from task log -"):
        return "indeterminee", "lecture_statut_impossible"
    if statut == "RUNNING" and fin is None:
        return "en_cours", None
    if statut == "RUNNING" or fin is None:
        return "indeterminee", "statut_contradictoire"
    if statut == "OK":
        return "succes", None
    if re.fullmatch(r"WARNINGS: [0-9]+", statut):
        return "avertissement", None
    if re.match(r"WARNINGS\b", statut.lstrip(), re.IGNORECASE):
        return "indeterminee", "avertissement_invalide"
    # UPID::read_status extrait le texte après TASK ERROR: sans conserver le préfixe.
    return "echec", None


def _projeter(ligne, noeud, since, until):
    if type(ligne) is not dict or type(ligne.get("upid")) is not str:
        return None, None
    upid = ligne["upid"]
    match = _UPID.fullmatch(upid)
    if not match or match[1] != noeud:
        return None, None
    identite = sha256(f"{_CLUSTER}\0{noeud}\0{upid}".encode("utf-8", "surrogatepass")).hexdigest()
    debut = ligne.get("starttime")
    if (ligne.get("node") != noeud or ligne.get("type") != "vzdump" or not unix(debut)
            or not since <= debut <= until or debut != int(match[2], 16)):
        return identite, None
    candidat = None
    if re.fullmatch(r"[1-9][0-9]{2,8}", match[3]):
        candidat = int(match[3])
    if "id" in ligne and ligne["id"] != match[3]:
        if type(ligne["id"]) is not int or ligne["id"] != candidat:
            return identite, None
    fin = ligne.get("endtime")
    if "endtime" in ligne and (not unix(fin) or fin < debut):
        fin, resultat, motif = None, "indeterminee", "fin_invalide"
    else:
        resultat, motif = _resultat(ligne.get("status"), fin)
    return identite, {
        "identite": identite, "noeud": noeud, "type": "vzdump", "vmid_candidat": candidat,
        "debut_unix": debut, "fin_unix": fin, "resultat": resultat, "motif": motif,
    }


@dataclass
class Suivi:
    requetes: int = 0
    pages: int = 0
    examinees: int = 0
    diagnostics: set = field(default_factory=set)
    limites: set = field(default_factory=set)
    observations: dict = field(default_factory=lambda: defaultdict(list))

    def examiner(self, lignes, noeud, since, until):
        self.pages += 1
        for ligne in lignes[:PAGE]:
            self.examinees += 1
            cle, observation = _projeter(ligne, noeud, since, until)
            if observation is None:
                self.diagnostics.add("observation_invalide")
            if cle is not None:
                self.observations[cle].append(observation)

    def retenir(self):
        executions = []
        for cle, valeurs in sorted(self.observations.items()):
            premiere = valeurs[0]
            if any(v != premiere for v in valeurs[1:]):
                self.diagnostics.add("identite_ambigue")
                continue
            if premiere is None:
                continue
            if len(valeurs) > 1:
                self.diagnostics.add("doublon")
            if premiere["resultat"] == "indeterminee":
                self.diagnostics.add("resultat_indetermine")
            executions.append(premiere)
        return executions


def verifier_execution(e, since, until):
    if type(e) is not dict or e.keys() != {
        "identite", "noeud", "type", "vmid_candidat", "debut_unix", "fin_unix", "resultat", "motif",
    }:
        raise ValueError
    if e["vmid_candidat"] is not None:
        valider_vmid(e["vmid_candidat"])
    debut, fin, statut = e["debut_unix"], e["fin_unix"], e["resultat"]
    motif = e["motif"]
    if statut == "indeterminee":
        if (motif not in ("statut_inconnu", "lecture_statut_impossible", "statut_contradictoire",
                          "avertissement_invalide", "fin_invalide")
                or (motif == "fin_invalide" and fin is not None)
                or (motif == "avertissement_invalide" and fin is None)):
            raise ValueError
    elif motif is not None:
        raise ValueError
    if (e["type"] != "vzdump" or not re.fullmatch("[0-9a-f]{64}", e["identite"])
            or not unix(debut) or not since <= debut <= until
            or (fin is not None and (not unix(fin) or fin < debut))
            or statut not in ("succes", "avertissement", "echec", "en_cours", "indeterminee")
            or (statut != "indeterminee" and (statut == "en_cours") != (fin is None))):
        raise ValueError
