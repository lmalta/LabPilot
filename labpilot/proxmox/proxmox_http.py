"""Transport HTTPS authentifié pour l'API Proxmox."""

import json
import os
import ssl
import urllib.error
import urllib.request
from http.client import HTTPException
from typing import NoReturn
from urllib.parse import urlsplit

from labpilot.commun.json_strict import lire_flottant_fini, refuser_constante


_MESSAGES = {
    "configuration_absente": "La configuration Proxmox est absente.",
    "configuration_invalide": "La configuration Proxmox est invalide.",
    "ca_absente": "Le certificat CA Proxmox est introuvable.",
    "ca_invalide": "Impossible de charger le certificat CA Proxmox.",
    "tls": "Échec de la validation TLS de Proxmox.",
    "connexion": "Connexion à Proxmox impossible.",
    "delai_depasse": "Délai de réponse Proxmox dépassé.",
    "redirection": "Redirection HTTP refusée pour Proxmox.",
    "authentification": "Authentification Proxmox refusée (HTTP 401).",
    "permissions": "Permissions Proxmox insuffisantes (HTTP 403).",
    "http": "Erreur HTTP lors de la consultation de Proxmox.",
    "json_invalide": "Réponse JSON Proxmox invalide.",
    "structure_invalide": "Structure de réponse Proxmox invalide.",
}


class ErreurProxmox(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(_MESSAGES[code])


def _lever_erreur(code: str) -> NoReturn:
    erreur = ErreurProxmox(code)
    try:
        raise erreur
    finally:
        # Python peut attacher une exception du contexte appelant lors du raise.
        erreur.__context__ = None


class _RefuserRedirections(urllib.request.HTTPRedirectHandler):
    def http_error_302(self, req, fp, code, msg, headers):
        # Refuser avant toute interprétation de l'en-tête Location.
        fp.close()
        _lever_erreur("redirection")

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


class TransportProxmox:
    def __init__(self, url: str, token_id: str, token_secret: str, ca: str):
        if not all((url, token_id, token_secret)):
            _lever_erreur("configuration_absente")

        try:
            adresse = urlsplit(url)
            port = adresse.port
        except ValueError:
            adresse = None

        if (
            adresse is None
            or adresse.scheme != "https"
            or not adresse.hostname
            or port == 0
            or adresse.username is not None
            or any(c in url for c in "\\?#")
            or any(c.isspace() or not c.isprintable() for c in url)
            or any(not 33 <= ord(c) <= 126 for c in token_id + token_secret)
        ):
            _lever_erreur("configuration_invalide")

        try:
            if not os.path.isfile(ca):
                _lever_erreur("ca_absente")
            contexte = ssl.create_default_context(cafile=ca)
        except (OSError, ValueError):
            contexte = None
        if contexte is None:
            _lever_erreur("ca_invalide")

        self._url = url.rstrip("/")
        self._en_tetes = {
            "Authorization": f"PVEAPIToken={token_id}={token_secret}",
            "Accept": "application/json",
        }
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=contexte),
            _RefuserRedirections(),
        )

    def lire_donnees(self, chemin: str, *, donnees: bytes | None = None, methode: str = "GET"):
        try:
            requete = urllib.request.Request(
                f"{self._url}{chemin}", data=donnees, headers=self._en_tetes, method=methode
            )
            with self._opener.open(requete, timeout=10) as reponse:
                contenu = json.load(
                    reponse,
                    parse_constant=refuser_constante,
                    parse_float=lire_flottant_fini,
                )
        except urllib.error.HTTPError as erreur:
            erreur.close()
            if 300 <= erreur.code < 400:
                code = "redirection"
            else:
                code = {401: "authentification", 403: "permissions"}.get(erreur.code, "http")
        except urllib.error.URLError as erreur:
            code = _code_connexion(erreur.reason)
        except (OSError, HTTPException) as erreur:
            code = _code_connexion(erreur)
        except (ValueError, RecursionError):
            code = "json_invalide"
        else:
            if not isinstance(contenu, dict) or "data" not in contenu:
                _lever_erreur("structure_invalide")
            return contenu["data"]

        # Lever après le bloc except pour détacher l'exception de transport.
        _lever_erreur(code)


def _code_connexion(erreur) -> str:
    if isinstance(erreur, ssl.SSLError):
        return "tls"
    if isinstance(erreur, TimeoutError):
        return "delai_depasse"
    return "connexion"
