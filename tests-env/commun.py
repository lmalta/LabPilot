"""Entrée manuelle Linux. Aucun import de LabPilot avant autorisation."""

import os
from pathlib import Path
import pwd
import re
import stat
import sys
from urllib.parse import urlsplit


RACINE = Path(__file__).resolve().parents[1]
MESSAGES = {
    0: "Succès.",
    1: "Exécution refusée.",
    2: "Configuration invalide.",
    3: "Authentification refusée.",
    4: "Permissions insuffisantes.",
    5: "Erreur TLS.",
    6: "Connexion impossible ou réponse invalide.",
}
VARIABLES = {
    "Home Assistant": ("HOME_ASSISTANT_URL", "HOME_ASSISTANT_TOKEN"),
    "Proxmox": ("PROXMOX_URL", "PROXMOX_TOKEN_ID", "PROXMOX_TOKEN_SECRET"),
}


def autoriser(cible):
    try:
        return (
            os.getuid() == os.geteuid()
            and pwd.getpwuid(os.getuid()).pw_name == "ubuntu"
            and sys.stdin.isatty() and sys.stdout.isatty()
            and input(f"Autoriser la vérification réelle ({cible}) ? Saisir OUI : ") == "OUI"
        )
    except (KeyError, OSError, EOFError, KeyboardInterrupt):
        return False


def charger(cibles):
    from dotenv.parser import parse_stream

    attendues = {nom for cible in cibles for nom in VARIABLES[cible]}
    valeurs = {}
    # Contrôler le descripteur réellement lu, sans suivre un lien ni bloquer sur un tube.
    fd = os.open(RACINE / ".env", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, encoding="utf-8") as fichier:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) not in (0o400, 0o600) or info.st_nlink != 1):
            raise ValueError
        for ligne in parse_stream(fichier):
            if ligne.error:
                raise ValueError
            if ligne.key in attendues:
                if ligne.key in valeurs or not re.fullmatch(r"[!-~]+", ligne.value or "") or "${" in ligne.value:
                    raise ValueError
                valeurs[ligne.key] = ligne.value
    if valeurs.keys() != attendues or os.getenv("SSLKEYLOGFILE"):
        raise ValueError
    return valeurs


def preparer(cibles, valeurs):
    # Le fichier vérifié est l'unique source des paramètres des deux clients.
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    sys.path.insert(0, str(RACINE))
    from labpilot.agent.tools import PROXMOX_CA_FILE, _client_home_assistant
    from labpilot.proxmox.proxmox_http import TransportProxmox

    clients = {}
    for cible in cibles:
        url, *jetons = (valeurs[nom] for nom in VARIABLES[cible])
        adresse = urlsplit(url)
        if adresse.path not in ("", "/") or "%" in adresse.netloc or adresse.netloc.endswith(":"):
            raise ValueError
        if cible == "Home Assistant":
            clients[cible] = _client_home_assistant(url, *jetons)
            if adresse.scheme == "http":
                print("Attention, Home Assistant utilise HTTP sans chiffrement du jeton.")
        else:
            if not re.fullmatch(r"[^@!=/]+@[^@!=/]+![^@!=/]+", jetons[0]):
                raise ValueError
            clients[cible] = TransportProxmox(url, *jetons, PROXMOX_CA_FILE).lire_donnees
    return clients


def verifier(cible, controle):
    if not autoriser(cible):
        return 1
    cibles = tuple(VARIABLES) if controle is None else (cible,)
    try:
        valeurs = charger(cibles)
        clients = preparer(cibles, valeurs)
    except Exception:
        return 2
    if controle is None:
        return 0
    try:
        if cible == "Home Assistant" and urlsplit(valeurs["HOME_ASSISTANT_URL"]).scheme == "http":
            if input("Autoriser cet envoi en clair ? Saisir HTTP : ") != "HTTP":
                return 1
        return 0 if controle(clients[cible]) else 6
    except (EOFError, KeyboardInterrupt):
        return 1
    except Exception as erreur:
        return {"authentification": 3, "permissions": 4, "tls": 5}.get(getattr(erreur, "code", None), 6)


def lancer(cible, controle=None):
    code = verifier(cible, controle)
    print(MESSAGES[code])
    return code
