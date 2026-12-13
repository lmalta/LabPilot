"""Supervision bornée de la résolution système pour le transport Ollama."""

import json
import os
import selectors
import subprocess
import sys
import time
from threading import Lock, Thread

from labpilot.commun.json_strict import lire_flottant_fini, refuser_constante


_BUDGET = 3.0
_ATTENTE_NETTOYAGE = 0.2
_MAX_ADRESSES = 64
_MAX_OCTETS = 8192
_VERROU = Lock()
_RESIDUEL = None

# L’interpréteur isolé n’importe ni LabPilot ni sa configuration. Le nom absolu
# est un argument de données, jamais du code, et NSS reste celui du système.
_PROGRAMME = """
import json
import socket
import sys

try:
    lignes = socket.getaddrinfo(sys.argv[1], None, socket.AF_UNSPEC,
                               socket.SOCK_STREAM, socket.IPPROTO_TCP)
except OSError:
    sys.exit(2)
if len(lignes) > int(sys.argv[2]):
    sys.exit(3)
adresses = []
for famille, _, _, _, adresse in lignes:
    if famille == socket.AF_INET and len(adresse) == 2:
        adresses.append([4, adresse[0], 0])
    elif famille == socket.AF_INET6 and len(adresse) == 4:
        adresses.append([6, adresse[0], adresse[3]])
    else:
        sys.exit(3)
print(json.dumps(adresses, separators=(",", ":"), allow_nan=False))
"""
_COMMANDE = (sys.executable, "-I", "-S", "-c", _PROGRAMME)


class _EchecResolution(Exception):
    """Signal interne. Le transport traduit le code en message public générique."""


def _lire_reponse(enfant, echeance):
    tampon = bytearray()
    fd = enfant.stdout.fileno()
    with selectors.DefaultSelector() as selecteur:
        selecteur.register(fd, selectors.EVENT_READ)
        while True:
            restant = echeance - time.monotonic()
            if restant <= 0 or not selecteur.select(restant):
                raise _EchecResolution("ollama_resolution_delai_depasse")
            if time.monotonic() >= echeance:
                raise _EchecResolution("ollama_resolution_delai_depasse")
            bloc = os.read(fd, _MAX_OCTETS + 1 - len(tampon))
            if not bloc:
                break
            tampon.extend(bloc)
            if len(tampon) > _MAX_OCTETS:
                raise _EchecResolution("ollama_resolution_invalide")
    restant = echeance - time.monotonic()
    if restant <= 0:
        raise _EchecResolution("ollama_resolution_delai_depasse")
    code = enfant.wait(timeout=restant)
    if time.monotonic() >= echeance:
        raise _EchecResolution("ollama_resolution_delai_depasse")
    if code == 3:
        raise _EchecResolution("ollama_resolution_invalide")
    if code != 0:
        raise _EchecResolution("ollama_resolution_echouee")
    if tampon.count(b"\n") != 1 or not tampon.endswith(b"\n"):
        raise _EchecResolution("ollama_resolution_invalide")
    return json.loads(
        tampon.decode("ascii"), parse_constant=refuser_constante,
        parse_float=lire_flottant_fini,
    )


def _nettoyer(enfant):
    global _RESIDUEL
    # Suivre l’enfant avant toute opération interruptible. Seule une
    # terminaison confirmée permet de retirer cette référence.
    _RESIDUEL = enfant
    try:
        try:
            if enfant.poll() is None:
                enfant.kill()
                enfant.wait(timeout=_ATTENTE_NETTOYAGE)
            _RESIDUEL = None
        except (OSError, subprocess.TimeoutExpired):
            pass
    finally:
        try:
            enfant.stdout.close()
        finally:
            if _RESIDUEL is not None:
                try:
                    Thread(target=enfant.wait, daemon=True).start()
                except RuntimeError:
                    # Le prochain appel pourra récupérer l’enfant via poll().
                    pass


def _resoudre_systeme(nom_absolu):
    global _RESIDUEL
    if not _VERROU.acquire(blocking=False):
        raise _EchecResolution("ollama_resolution_echouee")
    enfant = None
    try:
        if _RESIDUEL is not None:
            if _RESIDUEL.poll() is None:
                raise _EchecResolution("ollama_resolution_echouee")
            _RESIDUEL = None
        echeance = time.monotonic() + _BUDGET
        enfant = subprocess.Popen(
            (*_COMMANDE, nom_absolu, str(_MAX_ADRESSES)), env={}, shell=False,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        return _lire_reponse(enfant, echeance)
    except subprocess.TimeoutExpired:
        raise _EchecResolution("ollama_resolution_delai_depasse") from None
    except (ValueError, RecursionError):
        raise _EchecResolution("ollama_resolution_invalide") from None
    except OSError:
        raise _EchecResolution("ollama_resolution_echouee") from None
    finally:
        try:
            if enfant is not None:
                _nettoyer(enfant)
        finally:
            _VERROU.release()
