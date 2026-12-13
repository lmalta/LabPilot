"""Supervision des commandes et sondes du stockage Linux."""

import errno
import json
import os
import re
import selectors
import signal
import subprocess
import time
from contextlib import suppress
from threading import Lock

from labpilot.commun.json_strict import lire_flottant_fini, refuser_constante
from .stockage_budget import (
    BudgetStockage, ReserveInsuffisante, TempsEpuise, VolumeEpuise, _instant, _somme_inferieure,
)


_REPERTOIRES_SYSTEME = ("/usr/bin", "/bin", "/usr/sbin", "/sbin")
_ENVIRONNEMENT = {"LC_ALL": "C", "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}
_DELAI = 2.0
_DELAI_NETTOYAGE = 0.2
_PLAFOND = 1024 * 1024

_VERROU_LSBLK = Lock()
_VERROU_FINDMNT = Lock()
_VERROU_MESURES = Lock()
_VERROU_LVM = Lock()
_VERROU_ZFS = Lock()
_VERROU_SMART = Lock()
_PROCESSUS_RESIDUELS = {}


def _groupe_existant(pid):
    # Le signal 0 vérifie seulement l'existence. Après récupération du leader,
    # un groupe portant ce numéro peut avoir été créé par un autre processus.
    try:
        os.killpg(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        # Une vérification refusée ne permet pas de déclarer le groupe terminé.
        return True
    return True

def _famille_disponible(famille):
    processus = _PROCESSUS_RESIDUELS.get(famille)
    if processus is None:
        return True
    with suppress(OSError):
        if processus.poll() is not None and not _groupe_existant(processus.pid):
            del _PROCESSUS_RESIDUELS[famille]
            return True
    return False

def _nettoyer_processus(processus, termine):
    for flux in (processus.stdout, processus.stderr):
        with suppress(OSError):
            flux.close()
    if not termine:
        try:
            # WNOWAIT vérifie le lien de filiation sans libérer le PID du leader.
            os.waitid(os.P_PID, processus.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        except OSError:
            pass
        else:
            try:
                os.killpg(processus.pid, signal.SIGKILL)
            except OSError:
                with suppress(OSError):
                    processus.kill()
        try:
            processus.wait(timeout=_DELAI_NETTOYAGE)
        except (subprocess.TimeoutExpired, OSError):
            return processus
    # Un numéro de groupe encore présent impose une attente prudente, sans arrêt forcé.
    if _groupe_existant(processus.pid):
        return processus
    return None

def _executer_processus(famille, executables, arguments, echeance, plafond=_PLAFOND, *,
                        au_lancement=None, budget: BudgetStockage | None = None):
    """Sous verrou de famille, avec une échéance de travail déjà réduite par l'appelant.

    Seul le budget racine Linux peut être transmis dans budget. L'interface
    ne distingue pas la racine d'une vue secondaire. Le collecteur garde
    ces vues pour ses contrôles, vérifie ses réserves locales avant l'appel
    et calcule l'échéance absolue de travail dans le repère de budget.horloge.
    Le lanceur compare cette échéance à la limite globale après réserve de
    nettoyage, sans déduire deux fois cette réserve. budget_global_temps_epuise
    indique la fin du temps de travail global, qui peut précéder l'échéance racine.

    Après débit, le temps prime sur le dépassement unitaire, puis sur le
    volume global. Les données ne sont conservées qu'après ces contrôles.
    Le code unique peut masquer un volume épuisé. Collecteurs et orchestrateur
    doivent consulter le budget racine avant toute nouvelle acquisition.
    Le nettoyage obligatoire ne requalifie pas un résultat déjà complet.
    """
    if type(plafond) is not int or plafond <= 0:
        return None, None, None, "echec_commande"
    processus = None
    termine = False
    retour = stdout = stderr = None
    delai = "delai_depasse"
    horloge = time.monotonic if budget is None else budget.horloge
    try:
        if budget is not None:
            if not _famille_disponible(famille):
                return None, None, None, "processus_residuel"
            fin = budget.echeance_unitaire(_DELAI, reserve=_DELAI_NETTOYAGE)
            echeance = min(_instant(echeance), fin)
            if echeance == _somme_inferieure(budget.echeance, -_DELAI_NETTOYAGE):
                delai = "budget_global_temps_epuise"
            plafond = min(plafond, _PLAFOND)
        for executable in executables:
            if budget is not None:
                budget.verifier()
            if horloge() >= echeance:
                return None, None, None, delai
            try:
                processus = subprocess.Popen(
                    (executable, *arguments), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, shell=False, env=dict(_ENVIRONNEMENT), cwd="/", start_new_session=True,
                )
            except OSError as erreur:
                if budget is not None and horloge() >= echeance:
                    return None, None, None, delai
                if isinstance(erreur, FileNotFoundError):
                    continue
                if isinstance(erreur, PermissionError):
                    return None, None, None, "permissions_insuffisantes"
                code = "format_non_supporte" if erreur.errno == errno.ENOEXEC else "echec_commande"
                return None, None, None, code
            break
        else:
            return None, None, None, "outil_absent"

        if au_lancement is not None:
            au_lancement()
        if budget is None:
            stdout, stderr, code = _lire_flux(processus, echeance, plafond)
        else:
            if horloge() >= echeance:
                return None, None, None, delai
            stdout, stderr, code = _lire_flux(processus, echeance, plafond, budget, delai)
        if code is None:
            reste = _reste(echeance, budget)
            if budget is not None and reste <= 0:
                return None, None, None, delai
            retour = processus.wait(timeout=max(0, reste))
            termine = True
            if budget is not None and horloge() >= echeance:
                code = delai
    except TempsEpuise:
        code = "budget_global_temps_epuise"
    except VolumeEpuise:
        code = "budget_global_volume_epuise"
    except ReserveInsuffisante:
        code = "reserve_nettoyage_insuffisante"
    except subprocess.TimeoutExpired:
        code = delai
    except OSError:
        code = delai if budget is not None and horloge() >= echeance else "echec_commande"
    except ValueError:
        code = "echec_commande"
    finally:
        if processus is not None:
            # Le verrou de la famille couvre aussi le nettoyage. Une interruption
            # de celui-ci laisse le processus enregistré pour les appels suivants.
            _PROCESSUS_RESIDUELS[famille] = processus
            if _nettoyer_processus(processus, termine) is None:
                del _PROCESSUS_RESIDUELS[famille]
    if budget is not None and code:
        return None, None, None, code
    return stdout, stderr, retour, code


def _collecter_zfs(collecter_sous_verrou, *, budget: BudgetStockage | None = None):
    if not _VERROU_ZFS.acquire(blocking=False):
        return None, "collecte_zfs_en_cours"
    try:
        return collecter_sous_verrou() if budget is None else collecter_sous_verrou(budget=budget)
    finally:
        _VERROU_ZFS.release()


def _executer_zfs_sous_verrou(executables, arguments, *, budget: BudgetStockage | None = None):
    if budget is not None:
        # Le lanceur contrôle le résiduel puis la racine avant chaque commande.
        echeance = _somme_inferieure(_instant(budget.horloge()), _DELAI)
        return _executer_processus("zfs", executables, arguments, echeance, budget=budget)
    if not _famille_disponible("zfs"):
        return None, None, None, "processus_zfs_residuel"
    return _executer_processus("zfs", executables, arguments, time.monotonic() + _DELAI)

def _executer_inventaire(famille, executables, arguments, prefixe, cle_resultat, avertissement, *,
                         budget: BudgetStockage | None = None):
    if budget is None:
        stdout, stderr, retour, code = _executer_processus(famille, executables, arguments, time.monotonic() + _DELAI)
    else:
        echeance = _somme_inferieure(_instant(budget.horloge()), _DELAI)
        stdout, stderr, retour, code = _executer_processus(famille, executables, arguments, echeance, budget=budget)
    if code:
        return None, code
    messages = [ligne for ligne in stderr.splitlines() if ligne.startswith(prefixe)]
    permission = any(re.search(rb": (?:Permission denied|Operation not permitted)\s*$", ligne) for ligne in messages)
    format_incompatible = any(re.match(rb" (?:unknown column|unrecognized option|invalid option)\b", ligne[len(prefixe):])
                              for ligne in messages)
    if retour != 0:
        if permission:
            return None, "permissions_insuffisantes"
        if format_incompatible:
            return None, "format_non_supporte"
        return None, "echec_commande"
    try:
        document = json.loads(
            stdout.decode("utf-8"), object_pairs_hook=_objet_json,
            parse_constant=refuser_constante, parse_float=lire_flottant_fini,
        )
    except (ValueError, RecursionError):
        return None, "structure_invalide"
    if not isinstance(document, dict) or type(document.get(cle_resultat)) is not list:
        return None, "structure_invalide"
    diagnostic = "permissions_insuffisantes" if permission else avertissement if stderr.strip() else None
    return document[cle_resultat], diagnostic

def _objet_json(paires):
    objet = dict(paires)
    if len(objet) != len(paires):
        raise ValueError("Clé JSON dupliquée.")
    return objet

def _reste(echeance, budget):
    if budget is None:
        return echeance - time.monotonic()
    return _somme_inferieure(echeance, -_instant(budget.horloge()))


def _lire_flux(processus, echeance, plafond=_PLAFOND, budget=None, delai="delai_depasse"):
    stdout, stderr = bytearray(), bytearray()
    with selectors.DefaultSelector() as selecteur:
        selecteur.register(processus.stdout, selectors.EVENT_READ, stdout)
        selecteur.register(processus.stderr, selectors.EVENT_READ, stderr)
        while selecteur.get_map():
            reste = _reste(echeance, budget)
            if reste <= 0 or not (evenements := selecteur.select(reste)):
                return None, None, delai
            for cle, _ in evenements:
                disponible = plafond - len(stdout) - len(stderr)
                # L'octet témoin du plafond unitaire doit tenir dans le budget global.
                taille = min(65536, disponible + 1)
                if budget is not None:
                    if _reste(echeance, budget) <= 0:
                        return None, None, delai
                    taille = budget.limite_lecture(taille)
                    if not taille:
                        return None, None, "budget_global_volume_epuise"
                bloc = os.read(cle.fd, taille)
                if budget is not None:
                    # Les octets déjà acquis restent dus si le compteur est fiable.
                    if budget.compteur_fiable:
                        budget.consommer(len(bloc))
                    budget.verifier_integrite()
                    if _reste(echeance, budget) <= 0:
                        return None, None, delai
                if not bloc:
                    selecteur.unregister(cle.fileobj)
                elif len(bloc) > disponible:
                    return None, None, "sortie_trop_grande"
                elif budget is not None and not budget.octets_restants:
                    # Ce flux a livré des données, sa fin reste à établir.
                    return None, None, "budget_global_volume_epuise"
                else:
                    cle.data.extend(bloc)
    return stdout, stderr, None
