"""Conversions strictes : aucune valeur libre issue du serveur n'est affichée."""

import hashlib
import re
from datetime import datetime, timedelta, timezone

from ..stockage_contrats import CAPACITE_MAX


def identifiant(valeur):
    if type(valeur) is int and 0 < valeur <= 2**53 - 1:
        return str(valeur)
    raise ValueError("Identifiant invalide.")


def empreinte(valeur):
    if type(valeur) is not str or not 1 <= len(valeur) <= 1024 or not valeur.isprintable():
        raise ValueError("Référence invalide.")
    return hashlib.sha256(valeur.encode()).hexdigest()[:32]


def entier(valeur):
    return valeur if type(valeur) is int and 0 <= valeur <= CAPACITE_MAX else None


def propriete(objet):
    """Les champs formatés (par exemple 1.2T) ne sont jamais reconvertis."""
    if type(objet) is not dict:
        return None
    brut = objet.get("rawvalue")
    valeur = objet.get("parsed")
    if brut is None:
        return entier(valeur)
    if type(brut) is not str or not re.fullmatch("[0-9]{1,39}", brut):
        return None
    nombre = entier(int(brut))
    if valeur is not None and (type(valeur) is not int or valeur != nombre):
        return None
    return nombre


def quota(objet):
    valeur = propriete(objet)
    if valeur is not None:
        return {"mode": "borne", "octets": valeur} if valeur else {"mode": "illimite"}
    return None


def compression(objet):
    if type(objet) is dict:
        valeur = objet.get("value")
        if type(valeur) is str and re.fullmatch(
            r"on|off|lz4|lzjb|zle|gzip(?:-[1-9])?|zstd(?:-fast)?(?:-[0-9]{1,4})?", valeur.lower()
        ):
            return valeur.lower()
    return None


def ratio(objet):
    if type(objet) is dict:
        valeur = objet.get("rawvalue")
        if type(valeur) is str and re.fullmatch(r"[0-9]{1,11}(?:\.[0-9]{1,4})?x?", valeur):
            valeur = valeur.removesuffix("x")
            if int(valeur.replace(".", "")):
                return valeur
    return None


def date_utc(valeur):
    try:
        if type(valeur) is dict and set(valeur) == {"$date"} and type(valeur["$date"]) is int:
            instant = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=valeur["$date"])
        elif type(valeur) is str and len(valeur) <= 40 and "T" in valeur:
            instant = datetime.fromisoformat(valeur)
            if instant.tzinfo is None:
                return None
        else:
            return None
        return instant.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    except (ValueError, OverflowError):
        return None
