"""Client PBS séquentiel. Une instance correspond à un budget de collecte."""

import json
import re
import ssl
from hashlib import sha256
from http.client import HTTPException, HTTPSConnection
from ipaddress import ip_address
from urllib.parse import quote, urlsplit

from labpilot.commun.json_strict import lire_flottant_fini, refuser_constante
from labpilot.proxmox.proxmox_http import BudgetHTTP, ErreurProxmox, _objet_unique


_ROUTES = frozenset({"/api2/json/version"})
_MIO = 1024**2
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_IDENTITE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}")
_JETON = re.compile(r"[A-Za-z0-9_.+-]+@[A-Za-z0-9_.-]+![A-Za-z0-9_][A-Za-z0-9_.-]*")


class ErreurPBS(RuntimeError):
    """Seul un code local est restitué, sans exception réseau attachée."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(f"Transport PBS : {code}")


def _origine(url):
    if (type(url) is not str or len(url) > 512 or not url.isascii()
            or any(c in url for c in "\\?#%@") or any(not 33 <= ord(c) <= 126 for c in url)):
        raise ValueError
    adresse = urlsplit(url)
    hote = adresse.hostname
    if adresse.scheme != "https" or not hote or adresse.path not in ("", "/"):
        raise ValueError
    port = adresse.port
    if port == 0:
        raise ValueError
    # Comparer l'autorité entière pour exclure un port vide ou un suffixe après ].
    autorite = f"[{hote}]" if ":" in hote else hote
    if port is not None:
        autorite += f":{port}"
    if adresse.netloc.lower() != autorite:
        raise ValueError
    try:
        hote = str(ip_address(hote))
    except ValueError:
        labels = hote.split(".")
        if (len(hote) > 253 or not all(_LABEL.fullmatch(s) for s in labels)
                or all(re.fullmatch(r"(?:[0-9]+|0x[0-9a-f]+)", s) for s in labels)):
            raise ValueError
    return hote, port or 8007


def _contexte(ca):
    # PROTOCOL_TLS_CLIENT impose la chaîne de confiance et le contrôle de l'identité.
    contexte = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    if ca is None:
        contexte.load_default_certs(ssl.Purpose.SERVER_AUTH)
    else:
        contexte.load_verify_locations(cafile=ca)
    return contexte


def _decoder(reponse, budget):
    statut = reponse.status
    if 300 <= statut < 400:
        raise ErreurPBS("redirection")
    if statut != 200:
        raise ErreurPBS({401: "authentification", 403: "permissions"}.get(statut, "http"))
    longueurs = reponse.headers.get_all("Content-Length", [])
    transferts = reponse.headers.get_all("Transfer-Encoding", [])
    if (len(longueurs) > 1 or (transferts and longueurs)
            or (transferts and [v.lower() for v in transferts] != ["chunked"])
            or reponse.headers.get("Content-Encoding", "identity").lower() != "identity"):
        raise ErreurPBS("structure_invalide")
    corps = budget.lire(reponse)
    try:
        enveloppe = json.loads(corps.decode("utf-8"), object_pairs_hook=_objet_unique,
                               parse_constant=refuser_constante, parse_float=lire_flottant_fini)
    except (ValueError, RecursionError):
        raise ErreurPBS("json_invalide") from None
    if budget.expire():
        raise ErreurPBS("limite_collecte")
    if type(enveloppe) is not dict or type(enveloppe.get("data")) is not dict:
        raise ErreurPBS("structure_invalide")
    return enveloppe["data"]


class TransportPBS:
    """Transport direct sans découverte de proxy, redirection ni nouvelle tentative."""

    def __init__(self, *, identite: str, url: str, token_id: str, token_secret: str, ca: str | None = None):
        if (type(identite) is not str or not _IDENTITE.fullmatch(identite)
                or type(token_id) is not str or len(token_id) > 256 or not _JETON.fullmatch(token_id)
                or type(token_secret) is not str or not 1 <= len(token_secret) <= 1024
                or any(not 33 <= ord(c) <= 126 for c in token_secret)
                or (ca is not None and (type(ca) is not str or not ca.strip() or "\0" in ca))):
            raise ErreurPBS("configuration_invalide")
        try:
            self._hote, self._port = _origine(url)
        except ValueError:
            code = "configuration_invalide"
        else:
            try:
                self._contexte = _contexte(ca)
            except (OSError, ValueError):
                code = "ca_invalide"
            else:
                self._identite = sha256(f"pbs\0{identite}\0{self._hote}\0{self._port}".encode()).hexdigest()
                self._autorisation = f"PBSAPIToken {token_id}:{quote(token_secret, safe='')}"
                self._budget = BudgetHTTP(par_reponse=8 * _MIO, total=32 * _MIO, secondes=60)
                self._requetes = 0
                return
        raise ErreurPBS(code)

    @property
    def identite_serveur(self) -> str:
        return self._identite

    @property
    def requetes(self) -> int:
        return self._requetes

    @property
    def octets_lus(self) -> int:
        return 32 * _MIO - self._budget.restant

    def lire_donnees(self, route: str) -> dict:
        if type(route) is not str or route not in _ROUTES:
            raise ErreurPBS("route_interdite")
        if self._requetes >= 32:
            raise ErreurPBS("limite_collecte")
        try:
            delai = self._budget.delai()
            self._requetes += 1
            connexion = HTTPSConnection(self._hote, self._port, timeout=delai, context=self._contexte)
            try:
                connexion.set_debuglevel(0)
                connexion.request("GET", route, headers={"Authorization": self._autorisation,
                                                         "Accept": "application/json"})
                with connexion.getresponse() as reponse:
                    return _decoder(reponse, self._budget)
            finally:
                connexion.close()
        except (ErreurProxmox, ErreurPBS) as erreur:
            code = erreur.code
        except ssl.SSLError:
            code = "tls"
        except TimeoutError:
            code = "delai_depasse"
        except (OSError, HTTPException):
            code = "connexion"
        except (ValueError, OverflowError):
            code = "structure_invalide"
        # Sortir du gestionnaire pour ne conserver ni contexte ni cause sensibles.
        raise ErreurPBS(code)
