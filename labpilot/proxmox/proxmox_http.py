"""Transport HTTPS authentifié pour l'API Proxmox."""

import json
import os
import ssl
import urllib.error
import urllib.request
from http.client import HTTPException, IncompleteRead
from time import monotonic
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
    "limite_collecte": "Budget de collecte Proxmox épuisé.",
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


def _objet_unique(paires):
    objet = {}
    for cle, valeur in paires:
        if cle in objet:
            raise ValueError("Clé JSON dupliquée.")
        objet[cle] = valeur
    return objet


class BudgetHTTP:
    """Budget partagé entre appels séquentiels, en octets de corps HTTP lus."""

    def __init__(self, *, par_reponse: int, total: int, secondes: int):
        if any(type(n) is not int or n <= 0 for n in (par_reponse, total, secondes)):
            raise ValueError("Budget HTTP invalide.")
        self.par_reponse = par_reponse
        self.restant = total
        self.fin = monotonic() + secondes

    def delai(self):
        reste = self.fin - monotonic()
        if reste <= 0 or self.restant <= 0:
            _lever_erreur("limite_collecte")
        return min(10, reste)

    def expire(self):
        return monotonic() >= self.fin

    def lire(self, reponse):
        limite = min(self.par_reponse, self.restant)
        taille = reponse.headers.get("Content-Length")
        if taille is not None:
            if not taille.isascii() or not taille.isdecimal():
                _lever_erreur("structure_invalide")
            taille = int(taille)
            if taille > limite:
                _lever_erreur("limite_collecte")
        corps = bytearray()
        attendu = taille if taille is not None else limite
        while len(corps) < attendu:
            self.delai()
            try:
                bloc = reponse.read1(min(65536, attendu - len(corps)))
            except IncompleteRead as erreur:
                self.restant -= len(erreur.partial)
                raise
            if not bloc:
                break
            self.restant -= len(bloc)
            corps.extend(bloc)
        # Sans longueur connue, ne pas dépasser le plafond pour sonder la fin.
        if len(corps) == limite and taille is None:
            _lever_erreur("limite_collecte")
        if taille is not None and len(corps) != taille:
            _lever_erreur("structure_invalide")
        if self.expire():
            _lever_erreur("limite_collecte")
        return corps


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

    def lire_donnees(self, chemin: str, *, donnees: bytes | None = None, methode: str = "GET",
                     budget: BudgetHTTP | None = None):
        try:
            requete = urllib.request.Request(
                f"{self._url}{chemin}", data=donnees, headers=self._en_tetes, method=methode
            )
            with self._opener.open(requete, timeout=budget.delai() if budget else 10) as reponse:
                options = dict(parse_constant=refuser_constante, parse_float=lire_flottant_fini)
                if budget is None:
                    contenu = json.load(reponse, **options)
                else:
                    if reponse.getcode() != 200:
                        _lever_erreur("http")
                    contenu = json.loads(budget.lire(reponse), object_pairs_hook=_objet_unique, **options)
                    if budget.expire():
                        _lever_erreur("limite_collecte")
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
