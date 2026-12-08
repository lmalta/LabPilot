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

from .json_strict import lire_flottant_fini, refuser_constante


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

def _executer_processus(famille, executables, arguments, echeance, plafond=_PLAFOND, *, au_lancement=None):
    processus = None
    termine = False
    retour = stdout = stderr = None
    try:
        for executable in executables:
            if time.monotonic() >= echeance:
                return None, None, None, "delai_depasse"
            try:
                processus = subprocess.Popen(
                    (executable, *arguments), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, shell=False, env=dict(_ENVIRONNEMENT), cwd="/", start_new_session=True,
                )
            except FileNotFoundError:
                continue
            except PermissionError:
                return None, None, None, "permissions_insuffisantes"
            except OSError as erreur:
                code = "format_non_supporte" if erreur.errno == errno.ENOEXEC else "echec_commande"
                return None, None, None, code
            break
        else:
            return None, None, None, "outil_absent"

        if au_lancement is not None:
            au_lancement()
        stdout, stderr, code = _lire_flux(processus, echeance, plafond)
        if code is None:
            retour = processus.wait(timeout=max(0, echeance - time.monotonic()))
            termine = True
    except subprocess.TimeoutExpired:
        code = "delai_depasse"
    except (OSError, ValueError):
        code = "echec_commande"
    finally:
        if processus is not None:
            # Le verrou de la famille couvre aussi le nettoyage. Une interruption
            # de celui-ci laisse le processus enregistré pour les appels suivants.
            _PROCESSUS_RESIDUELS[famille] = processus
            if _nettoyer_processus(processus, termine) is None:
                del _PROCESSUS_RESIDUELS[famille]
    return stdout, stderr, retour, code


def _collecter_zfs(collecter_sous_verrou):
    if not _VERROU_ZFS.acquire(blocking=False):
        return None, "collecte_zfs_en_cours"
    try:
        return collecter_sous_verrou()
    finally:
        _VERROU_ZFS.release()


def _executer_zfs_sous_verrou(executables, arguments):
    if not _famille_disponible("zfs"):
        return None, None, None, "processus_zfs_residuel"
    return _executer_processus("zfs", executables, arguments, time.monotonic() + _DELAI)

def _executer_inventaire(famille, executables, arguments, prefixe, cle_resultat, avertissement):
    stdout, stderr, retour, code = _executer_processus(famille, executables, arguments, time.monotonic() + _DELAI)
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

def _lire_flux(processus, echeance, plafond=_PLAFOND):
    stdout, stderr = bytearray(), bytearray()
    with selectors.DefaultSelector() as selecteur:
        selecteur.register(processus.stdout, selectors.EVENT_READ, stdout)
        selecteur.register(processus.stderr, selectors.EVENT_READ, stderr)
        while selecteur.get_map():
            reste = echeance - time.monotonic()
            if reste <= 0 or not (evenements := selecteur.select(reste)):
                return None, None, "delai_depasse"
            for cle, _ in evenements:
                disponible = plafond - len(stdout) - len(stderr)
                bloc = os.read(cle.fd, min(65536, disponible + 1))
                if not bloc:
                    selecteur.unregister(cle.fileobj)
                elif len(bloc) > disponible:
                    return None, None, "sortie_trop_grande"
                else:
                    cle.data.extend(bloc)
    return stdout, stderr, None
