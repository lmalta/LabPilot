"""Collecte interne supervisée des configurations réseau des invités Proxmox."""

import json
import os
import selectors
import subprocess
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from threading import Lock, Thread, local
from typing import NamedTuple

from .audit_mac_contrats import _MAX_CONFIGURATIONS, _couverture, _diagnostic, _occurrence
from labpilot.commun.json_strict import lire_flottant_fini, refuser_constante
from labpilot.proxmox.proxmox_http import ErreurProxmox
from .reseau_contrats import _entier, _mac_eligible
from .reseau_proxmox import (
    _CibleInvite,
    _INVENTAIRE_CLUSTER,
    _lire_configuration_invite,
    _occurrences_mac_invite,
    _transport_proxmox,
)


_MAX_LECTURES = 4
_BUDGET_COLLECTE = 110
_RESERVE_SORTIE = 10
_MAX_INVENTAIRE = 20_000
_MAX_MESSAGE = 2 * 1024 * 1024
_MAX_CANAL = 32 * 1024 * 1024
_COMMANDE = (sys.executable, "-m", "labpilot.reseau.audit_mac_collecte")
_VERROU = Lock()
_RESIDUEL = None


class _LimiteCanal(ValueError):
    pass


class _Collecte(NamedTuple):
    couverture: dict
    occurrences: list
    diagnostics: list
    etat_execution: str


def _vmid_indexable(vmid):
    # Les alias servent uniquement à détecter une ambiguïté. La cible exige un int exact.
    if isinstance(vmid, str):
        chiffres = vmid.strip().removeprefix("+")
        if not chiffres.isascii() or not chiffres.isdecimal():
            return None
        chiffres = chiffres.lstrip("0")
        if not 1 <= len(chiffres) <= 16:
            return None
        vmid = int(chiffres)
    if isinstance(vmid, (int, float)) and 1 <= vmid <= 2**53 - 1 and vmid % 1 == 0:
        return int(vmid)
    return None


def _indexer_invites(ressources):
    """Compte une cible par identité indexable et une par entrée sans identité indexable."""
    if not isinstance(ressources, list):
        raise ErreurProxmox("structure_invalide")
    if len(ressources) > _MAX_INVENTAIRE:
        raise _LimiteCanal("Inventaire d’audit hors limites.")
    par_vmid = defaultdict(list)
    non_resolues = 0
    for ligne in ressources:
        vmid = _vmid_indexable(ligne.get("vmid")) if isinstance(ligne, dict) else None
        if vmid is None:
            non_resolues += 1
            continue
        par_vmid[vmid].append(ligne)
    cibles = []
    for _, lignes in sorted(par_vmid.items()):
        if len(lignes) != 1:
            non_resolues += 1
            continue
        ligne = lignes[0]
        try:
            cible = _CibleInvite(ligne["vmid"], ligne.get("type"), ligne.get("node"), ligne.get("status"))
        except (RuntimeError, ValueError):
            non_resolues += 1
        else:
            cibles.append(cible)
    return cibles, non_resolues


def _resultat_invite(transport, cible):
    collecte = _lire_configuration_invite(transport, cible)
    section = collecte[0]
    occurrences, bilan = _occurrences_mac_invite(cible, *collecte)
    nombre_rejets = section.get("nombre_rejets", 0)
    diagnostics = [
        {"source": "configuration_courante", "code": code, "vmid": cible.vmid}
        for code in section["diagnostics"]
    ] + bilan["diagnostics"]
    if nombre_rejets:
        diagnostics.append({
            "source": "configuration_courante", "code": "lignes_rejetees",
            "vmid": cible.vmid, "nombre": nombre_rejets,
        })
    if section["etat"] != "connu" or (nombre_rejets and not section["lignes"] and not occurrences):
        etat = "indisponibles"
    elif diagnostics:
        etat = "partielles"
    else:
        etat = "completes"
    return {
        "type": "resultat", "vmid": cible.vmid, "etat": etat,
        "occurrences": occurrences, "diagnostics": diagnostics,
    }


def _collecter_enfant(envoyer, echeance, creer_transport):
    try:
        transport = creer_transport()
        if time.monotonic() >= echeance:
            envoyer({"type": "erreur", "code": "budget_temps_atteint"})
            return
        ressources = transport.lire_donnees(f"{_INVENTAIRE_CLUSTER}?type=vm", methode="GET")
        cibles, non_resolues = _indexer_invites(ressources)
    except ErreurProxmox as erreur:
        envoyer({"type": "erreur", "code": erreur.code})
        return
    envoyer({
        "type": "inventaire", "cibles": [asdict(cible) for cible in cibles],
        "cibles_non_resolues": non_resolues,
    })

    transports = local()

    def lire(cible):
        if not envoyer({"type": "debut", "vmid": cible.vmid}, avant=echeance):
            return False
        # Une tentative autorisée peut être interrompue avant l’émission effective du GET.
        if time.monotonic() >= echeance:
            return False
        try:
            if not hasattr(transports, "client"):
                transports.client = creer_transport()
            if time.monotonic() >= echeance:
                return False
            resultat = _resultat_invite(transports.client, cible)
            envoyer(resultat)
        except (ErreurProxmox, OverflowError, RecursionError, ValueError) as erreur:
            code = erreur.code if isinstance(erreur, ErreurProxmox) else "limite_depassee"
            envoyer({
                "type": "resultat", "vmid": cible.vmid, "etat": "indisponibles",
                "occurrences": [], "diagnostics": [{
                    "source": "configuration_courante", "code": code, "vmid": cible.vmid,
                }],
            })
        return True

    with ThreadPoolExecutor(max_workers=_MAX_LECTURES) as pool:
        # L’ordonnancement par lots fixe le périmètre et borne également la file.
        retenues = cibles[:_MAX_CONFIGURATIONS]
        for debut in range(0, len(retenues), _MAX_LECTURES):
            if time.monotonic() >= echeance:
                envoyer({"type": "erreur", "code": "budget_temps_atteint"})
                return
            terminees = list(pool.map(lire, retenues[debut:debut + _MAX_LECTURES]))
            if not all(terminees):
                envoyer({"type": "erreur", "code": "budget_temps_atteint"})
                return
    envoyer({"type": "fin"})


class _Protocole:
    def __init__(self):
        self.cibles = None
        self.non_resolues = 0
        self.commencees = set()
        self.resultats = {}
        self.etat_execution = None
        self.diagnostics = []

    def recevoir(self, message):
        if self.etat_execution is not None or not isinstance(message, dict):
            raise ValueError("Événement d’audit invalide.")
        evenement = message.get("type")
        if evenement == "inventaire" and self.cibles is None:
            self._inventaire(message)
        elif evenement == "erreur" and set(message) == {"type", "code"}:
            self.signaler(message["code"])
            self.etat_execution = "erreur_enfant"
        elif evenement == "fin" and self.cibles is not None and set(message) == {"type"}:
            if len(self.resultats) != min(len(self.cibles), _MAX_CONFIGURATIONS):
                raise ValueError("Fin d’audit prématurée.")
            self.etat_execution = "fin_normale"
        elif evenement in ("debut", "resultat") and self.cibles is not None:
            vmid = _entier(message.get("vmid"), 1)
            if vmid not in self.cibles:
                raise ValueError("Cible hors inventaire.")
            if evenement == "debut":
                if (
                    set(message) != {"type", "vmid"} or vmid in self.commencees
                    or len(self.commencees) >= _MAX_CONFIGURATIONS
                    or len(self.commencees) - len(self.resultats) >= _MAX_LECTURES
                    or vmid > self.dernier_permis
                ):
                    raise ValueError("Tentative d’audit incohérente.")
                self.commencees.add(vmid)
            else:
                self._resultat(vmid, message)
        else:
            raise ValueError("Transition d’audit invalide.")

    def _inventaire(self, message):
        entrees = message.get("cibles")
        if set(message) != {"type", "cibles", "cibles_non_resolues"} or not isinstance(entrees, list):
            raise ValueError("Inventaire d’audit invalide.")
        non_resolues = _entier(message["cibles_non_resolues"], 0, _MAX_INVENTAIRE)
        if len(entrees) + non_resolues > _MAX_INVENTAIRE:
            raise ValueError("Inventaire d’audit hors limites.")
        cibles = {}
        for entree in entrees:
            if not isinstance(entree, dict) or set(entree) != {"vmid", "type_invite", "noeud", "etat"}:
                raise ValueError("Cible d’audit invalide.")
            cible = _CibleInvite(**entree)
            if cible.etat != entree["etat"] or cible.vmid in cibles:
                raise ValueError("Cible d’audit incohérente.")
            cibles[cible.vmid] = cible
        self.cibles = cibles
        self.non_resolues = non_resolues
        permis = sorted(cibles)[:_MAX_CONFIGURATIONS]
        self.dernier_permis = permis[-1] if permis else 0
        if non_resolues:
            self.diagnostics.append({
                "source": "inventaire", "code": "cible_non_resolue", "nombre": non_resolues,
            })
        if len(cibles) > _MAX_CONFIGURATIONS:
            self.diagnostics.append({
                "source": "audit", "code": "plafond_configurations",
                "nombre": len(cibles) - _MAX_CONFIGURATIONS,
            })

    def _resultat(self, vmid, message):
        if vmid not in self.commencees or vmid in self.resultats:
            raise ValueError("Résultat d’audit sans tentative en cours.")
        etat = message.get("etat")
        occurrences = message.get("occurrences")
        diagnostics = message.get("diagnostics")
        if (
            set(message) != {"type", "vmid", "etat", "occurrences", "diagnostics"}
            or etat not in ("completes", "partielles", "indisponibles")
            or not isinstance(occurrences, list) or not isinstance(diagnostics, list)
            or (etat == "completes") == bool(diagnostics)
            or (etat == "indisponibles" and occurrences)
        ):
            raise ValueError("Résultat d’audit incohérent.")
        cible = self.cibles[vmid]
        etat_attendu = {"running": "actif", "stopped": "arrete"}.get(cible.etat)
        projetees = []
        preuves = defaultdict(dict)
        for valeur in occurrences:
            mac, ligne = _occurrence(valeur)
            if (
                ligne["vmid"] != vmid or ligne["type"] != cible.type_invite or ligne["noeud"] != cible.noeud
                or ligne["etat"]["valeur"] != etat_attendu or not _mac_eligible(mac)
                or (ligne["qualite"] != "validee" and etat != "partielles")
            ):
                raise ValueError("Occurrence incompatible avec la cible.")
            preuve = preuves[ligne["interface"]]
            if mac in preuve or (preuve and (ligne["qualite"] == "validee" or "validee" in preuve.values())):
                raise ValueError("Occurrence d’audit dupliquée ou contradictoire.")
            preuve[mac] = ligne["qualite"]
            projetees.append({"mac": mac, **ligne})
        valides = [_diagnostic(d) for d in diagnostics]
        if any(d["source"] != "configuration_courante" or d.get("vmid") != vmid for d in valides):
            raise ValueError("Diagnostic incompatible avec la cible.")
        self.resultats[vmid] = (etat, sorted(projetees, key=lambda o: (o["interface"], o["mac"])), valides)

    def signaler(self, code):
        source = "inventaire" if self.cibles is None else "audit"
        self.diagnostics.append(_diagnostic({"source": source, "code": code}))

    def interrompre(self, code):
        self.signaler(code)
        self.etat_execution = "interruption_superviseur"

    def restitution(self):
        inventaire = self.cibles is not None
        compteurs = Counter(etat for etat, _, _ in self.resultats.values())
        couverture = _couverture({
            "recenses": len(self.cibles) + self.non_resolues if inventaire else None,
            "cibles_non_resolues": self.non_resolues,
            "completes": compteurs["completes"],
            "partielles": compteurs["partielles"],
            "indisponibles": compteurs["indisponibles"],
            "interrompues": len(self.commencees) - len(self.resultats),
            "non_tentees": len(self.cibles) - len(self.commencees) if inventaire else 0,
        })
        occurrences = []
        diagnostics = list(self.diagnostics)
        for _, lignes, codes in (self.resultats[vmid] for vmid in sorted(self.resultats)):
            occurrences.extend(lignes)
            diagnostics.extend(codes)
        diagnostics.sort(key=lambda d: (d["source"], d.get("vmid", 0), d["code"], d.get("nombre", 0)))
        return _Collecte(couverture, occurrences, diagnostics, self.etat_execution)


def _objet_sans_doublon(paires):
    objet = dict(paires)
    if len(objet) != len(paires):
        raise ValueError("Clé d’événement dupliquée.")
    return objet


def _recevoir_evenements(fd, protocole, echeance):
    tampon = bytearray()
    taille = 0
    with selectors.DefaultSelector() as selecteur:
        selecteur.register(fd, selectors.EVENT_READ)
        while (restant := echeance - time.monotonic()) > 0 and selecteur.select(restant):
            bloc = os.read(fd, 65536)
            if not bloc:
                if tampon or protocole.etat_execution is None:
                    protocole.interrompre("collecte_interrompue")
                return
            restant_canal = _MAX_CANAL - taille
            tampon.extend(bloc[:restant_canal])
            taille += min(len(bloc), restant_canal)
            while (fin := tampon.find(b"\n")) >= 0:
                if time.monotonic() >= echeance:
                    protocole.interrompre("budget_temps_atteint")
                    return
                if fin > _MAX_MESSAGE:
                    protocole.interrompre("limite_depassee")
                    return
                message = json.loads(
                    tampon[:fin], object_pairs_hook=_objet_sans_doublon,
                    parse_constant=refuser_constante, parse_float=lire_flottant_fini,
                )
                del tampon[:fin + 1]
                protocole.recevoir(message)
            if len(bloc) > restant_canal or len(tampon) > _MAX_MESSAGE:
                protocole.interrompre("limite_depassee")
                return
            if protocole.etat_execution == "erreur_enfant":
                return
    protocole.interrompre("budget_temps_atteint")


def _recuperer(enfant, echeance, fin_normale):
    if enfant.poll() is not None:
        return True
    if not fin_normale:
        enfant.terminate()
    try:
        enfant.wait(timeout=min(1, max(0, echeance - time.monotonic())))
        return True
    except subprocess.TimeoutExpired:
        enfant.kill()
    try:
        enfant.wait(timeout=max(0, echeance - time.monotonic()))
        return True
    except subprocess.TimeoutExpired:
        return False


def _recuperer_differe(enfant):
    # Sans timeout, Popen attend dans le noyau. Seul ce thread daemon est bloqué.
    enfant.wait()


def _superviser(commande, budget, reserve):
    global _RESIDUEL
    protocole = _Protocole()
    echeance = time.monotonic() + budget
    if not _VERROU.acquire(blocking=False):
        protocole.interrompre("collecte_interrompue")
        return protocole.restitution()
    try:
        if _RESIDUEL is not None:
            if _RESIDUEL.poll() is None:
                protocole.interrompre("collecte_interrompue")
                return protocole.restitution()
            _RESIDUEL = None
        enfant = None
        lecture = ecriture = None
        try:
            lecture, ecriture = os.pipe()
            enfant = subprocess.Popen(
                [*commande, str(ecriture), str(echeance)], pass_fds=(ecriture,),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            _RESIDUEL = enfant
            try:
                os.close(ecriture)
            finally:
                ecriture = None
            _recevoir_evenements(lecture, protocole, echeance)
        except (ValueError, RuntimeError, TypeError, RecursionError, OverflowError):
            protocole.interrompre("structure_invalide")
        except OSError:
            protocole.interrompre("collecte_interrompue")
        finally:
            # Couvrir aussi une interruption entre le retour de Popen et son suivi.
            if enfant is not None:
                _RESIDUEL = enfant
            try:
                try:
                    if ecriture is not None:
                        os.close(ecriture)
                finally:
                    if lecture is not None:
                        os.close(lecture)
                if enfant is not None:
                    # Garder une marge pour la restitution après le nettoyage.
                    limite_nettoyage = min(time.monotonic() + max(0, reserve - 1), echeance + max(0, reserve - 1))
                    fin_normale = protocole.etat_execution == "fin_normale"
                    if _recuperer(enfant, limite_nettoyage, fin_normale):
                        _RESIDUEL = None
                        if fin_normale and enfant.returncode:
                            protocole.interrompre("collecte_interrompue")
                    else:
                        protocole.interrompre("collecte_interrompue")
            finally:
                if enfant is not None and _RESIDUEL is enfant:
                    interruption_active = isinstance(sys.exception(), KeyboardInterrupt)
                    try:
                        Thread(target=_recuperer_differe, args=(enfant,), daemon=True).start()
                    except RuntimeError:
                        # Un appel ultérieur vérifiera l’état de l’enfant via poll().
                        pass
                    except KeyboardInterrupt:
                        if not interruption_active:
                            raise
        return protocole.restitution()
    finally:
        _VERROU.release()


def _collecter_configurations_mac():
    """Renvoie les données et l’état d’exécution pour la future agrégation."""
    return _superviser(_COMMANDE, _BUDGET_COLLECTE, _RESERVE_SORTIE)


def _executer_enfant(fd, echeance, creer_transport):
    verrou = Lock()
    with os.fdopen(fd, "wb") as canal:
        def envoyer(message, *, avant=None):
            ligne = json.dumps(message, allow_nan=False, separators=(",", ":")).encode("ascii")
            if len(ligne) > _MAX_MESSAGE:
                raise _LimiteCanal("Événement d’audit trop volumineux.")
            with verrou:
                if avant is not None and time.monotonic() >= avant:
                    return False
                canal.write(ligne + b"\n")
                canal.flush()
            return True

        try:
            _collecter_enfant(envoyer, echeance, creer_transport)
        except OSError:
            return
        except _LimiteCanal:
            envoyer({"type": "erreur", "code": "limite_depassee"})
        except Exception:
            envoyer({"type": "erreur", "code": "collecte_interrompue"})


if __name__ == "__main__":
    _executer_enfant(int(sys.argv[1]), float(sys.argv[2]), _transport_proxmox)
