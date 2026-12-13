"""Politique d’origine et transport direct pour les clients Ollama Python."""

import http.client
import ipaddress
import json
import re
import socket
import ssl
from contextlib import ExitStack
from dataclasses import dataclass

from labpilot.commun.json_strict import lire_flottant_fini, refuser_constante
from .ollama_resolution import _EchecResolution, _MAX_ADRESSES, _resoudre_systeme


_MESSAGES = {
    "ollama_configuration_absente": "L’origine Ollama est absente.",
    "ollama_configuration_invalide": "La configuration Ollama est invalide.",
    "ollama_politique_absente": "La politique de destination Ollama est absente.",
    "ollama_politique_invalide": "La politique de destination Ollama est invalide.",
    "ollama_schema_non_autorise": "Le schéma de l’origine Ollama est refusé.",
    "ollama_destination_non_admissible": "L’adresse Ollama est hors des plages admises.",
    "ollama_destination_non_approuvee": "L’origine Ollama n’est pas approuvée.",
    "ollama_resolution_echouee": "La résolution système d’Ollama a échoué.",
    "ollama_resolution_delai_depasse": "Le délai de résolution d’Ollama a expiré.",
    "ollama_resolution_vide": "La résolution d’Ollama n’a retourné aucune adresse.",
    "ollama_resolution_invalide": "La réponse de résolution d’Ollama est invalide.",
    "ollama_resolution_interdite": "La résolution d’Ollama contient une adresse interdite.",
    "ollama_pair_inattendu": "Le pair Ollama ne correspond pas à la destination approuvée.",
    "ollama_redirection_refusee": "La redirection HTTP Ollama a été refusée.",
    "ollama_tls": "La validation TLS d’Ollama a échoué.",
    "ollama_connexion": "La connexion à Ollama a échoué.",
    "ollama_delai_depasse": "Le délai de connexion ou de réponse Ollama a expiré.",
    "ollama_http": "Ollama a retourné une erreur HTTP.",
    "ollama_reponse_invalide": "La réponse Ollama est invalide.",
}

_ORIGINE = re.compile(r"([a-z][a-z0-9+.-]*)://(\[[0-9a-fA-F:]+\]|[A-Za-z0-9.-]+):([1-9][0-9]{0,4})/?")
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_PRIVES = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")))
_BOUCLAGES = tuple(map(ipaddress.ip_network, ("127.0.0.0/8", "::1/128")))
_AUTORISATION = object()
_PLAN = object()


class ErreurOllama(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(_MESSAGES[code])


def _refuser(code):
    erreur = ErreurOllama(code)
    try:
        raise erreur
    finally:
        erreur.__context__ = None


@dataclass(frozen=True, slots=True)
class _Origine:
    schema: str
    type_hote: str
    hote: str
    port: int

    @property
    def autorite(self):
        hote = f"[{self.hote}]" if self.type_hote == "ipv6" else self.hote
        return f"{hote}:{self.port}"

    @property
    def canonique(self):
        return f"{self.schema}://{self.autorite}"


@dataclass(frozen=True, slots=True, init=False)
class OrigineApprouvee:
    origine: _Origine

    def __init__(self, origine, *, sceau=None):
        if sceau is not _AUTORISATION:
            _refuser("ollama_destination_non_approuvee")
        object.__setattr__(self, "origine", origine)


@dataclass(frozen=True, slots=True, init=False)
class PlanConnexion:
    approbation: OrigineApprouvee
    adresse: str
    famille: socket.AddressFamily

    def __init__(self, approbation, adresse, famille, *, sceau=None):
        if sceau is not _PLAN:
            _refuser("ollama_destination_non_approuvee")
        object.__setattr__(self, "approbation", approbation)
        object.__setattr__(self, "adresse", adresse)
        object.__setattr__(self, "famille", famille)


def _ip(valeur):
    if not isinstance(valeur, str) or "%" in valeur or (":" in valeur and "." in valeur):
        return None
    try:
        return ipaddress.ip_address(valeur)
    except ValueError:
        return None


def _admissible(adresse, *, dns):
    plages = _PRIVES if dns else _PRIVES + _BOUCLAGES
    return any(adresse in plage for plage in plages)


def _analyser(valeur):
    correspondance = _ORIGINE.fullmatch(valeur)
    if not correspondance:
        _refuser("ollama_configuration_invalide")
    schema, hote, port = correspondance.groups()
    if schema not in ("http", "https"):
        _refuser("ollama_schema_non_autorise")
    port = int(port)
    if port > 65535:
        _refuser("ollama_configuration_invalide")

    if hote.startswith("["):
        adresse = _ip(hote[1:-1])
        if not isinstance(adresse, ipaddress.IPv6Address) or adresse.ipv4_mapped is not None:
            _refuser("ollama_configuration_invalide")
    else:
        adresse = _ip(hote)
    if adresse is not None:
        if not _admissible(adresse, dns=False):
            _refuser("ollama_destination_non_admissible")
        return _Origine(schema, f"ipv{adresse.version}", str(adresse), port)

    hote = hote.removesuffix(".").lower()
    labels = hote.split(".")
    if (len(hote) > 253 or len(labels) < 2 or not labels[-1][:1].isalpha()
            or labels[-1] == "localhost"
            or any(not _LABEL.fullmatch(label) or label.startswith("xn--") for label in labels)):
        _refuser("ollama_configuration_invalide")
    return _Origine(schema, "dns", hote, port)


def autoriser_origine(url, liste):
    if url is None or url == "":
        _refuser("ollama_configuration_absente")
    if liste is None or liste == "":
        _refuser("ollama_politique_absente")
    if not isinstance(liste, str):
        _refuser("ollama_politique_invalide")

    try:
        origines = [_analyser(entree.strip(" ")) for entree in liste.split(",")]
    except ErreurOllama:
        _refuser("ollama_politique_invalide")
    if len(set(origines)) != len(origines):
        _refuser("ollama_politique_invalide")
    if not isinstance(url, str):
        _refuser("ollama_configuration_invalide")
    origine = _analyser(url)
    if origine not in origines:
        _refuser("ollama_destination_non_approuvee")
    return OrigineApprouvee(origine, sceau=_AUTORISATION)


def _selectionner(reponse):
    if not isinstance(reponse, list) or len(reponse) > _MAX_ADRESSES:
        _refuser("ollama_resolution_invalide")
    adresses = []
    for ligne in reponse:
        if (not isinstance(ligne, list) or len(ligne) != 3
                or type(ligne[0]) is not int or type(ligne[2]) is not int or ligne[2] != 0):
            _refuser("ollama_resolution_invalide")
        adresse = _ip(ligne[1])
        if adresse is None or adresse.version != ligne[0]:
            _refuser("ollama_resolution_invalide")
        adresses.append(adresse)
    if not adresses:
        _refuser("ollama_resolution_vide")
    if any(not _admissible(adresse, dns=True) for adresse in adresses):
        _refuser("ollama_resolution_interdite")
    return min(set(adresses), key=lambda adresse: (adresse.version, int(adresse)))


def preparer_connexion(approbation):
    if type(approbation) is not OrigineApprouvee or not hasattr(approbation, "origine"):
        _refuser("ollama_destination_non_approuvee")
    origine = approbation.origine
    if origine.type_hote == "dns":
        try:
            reponse = _resoudre_systeme(origine.hote + ".")
        except _EchecResolution as erreur:
            _refuser(erreur.args[0])
        adresse = _selectionner(reponse)
    else:
        adresse = ipaddress.ip_address(origine.hote)
    famille = socket.AF_INET if adresse.version == 4 else socket.AF_INET6
    return PlanConnexion(approbation, str(adresse), famille, sceau=_PLAN)


class _ConnexionSansRepli(http.client.HTTPConnection):
    def connect(self):
        _refuser("ollama_connexion")


def _securiser_tls(sock, origine):
    # Contrairement à create_default_context(), ce chemin n’active pas
    # SSLKEYLOGFILE. PROTOCOL_TLS_CLIENT exige une chaîne et une identité valides.
    contexte = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    contexte.hostname_checks_common_name = False
    contexte.load_default_certs()
    connexion = contexte.wrap_socket(sock, server_hostname=origine.hote)
    try:
        san = connexion.getpeercert().get("subjectAltName", ())
        if origine.type_hote == "dns":
            identite = any(type_san == "DNS" and valeur.lower() == origine.hote for type_san, valeur in san)
        else:
            identite = any(
                type_san == "IP Address" and _ip(valeur) == ipaddress.ip_address(origine.hote)
                for type_san, valeur in san
            )
        if not identite:
            _refuser("ollama_tls")
    except BaseException:
        connexion.close()
        raise
    return connexion


_ROUTES = {
    "chat": ("POST", "/api/chat"),
    "version": ("GET", "/api/version"),
    "tags": ("GET", "/api/tags"),
    "ps": ("GET", "/api/ps"),
}


def _echanger(approbation, plan, operation, donnees=None, *, delai=None):
    if (type(approbation) is not OrigineApprouvee or type(plan) is not PlanConnexion
            or getattr(plan, "approbation", None) is not approbation):
        _refuser("ollama_destination_non_approuvee")

    if type(operation) is not str or operation not in _ROUTES:
        _refuser("ollama_configuration_invalide")
    methode, route = _ROUTES[operation]
    origine = approbation.origine
    phase_tls = False
    try:
        corps = None if donnees is None else json.dumps(donnees, allow_nan=False).encode("utf-8")
        with ExitStack() as ressources:
            sock = ressources.enter_context(socket.socket(plan.famille, socket.SOCK_STREAM))
            if delai is not None:
                sock.settimeout(delai)
            destination = (plan.adresse, origine.port)
            if plan.famille == socket.AF_INET6:
                destination += (0, 0)
            sock.connect(destination)
            pair = sock.getpeername()
            if (_ip(pair[0]) != _ip(plan.adresse) or pair[1] != origine.port
                    or (plan.famille == socket.AF_INET6 and pair[3] != 0)):
                _refuser("ollama_pair_inattendu")
            if origine.schema == "https":
                phase_tls = True
                sock = ressources.enter_context(_securiser_tls(sock, origine))
                phase_tls = False

            # Host explicite, socket déjà contrôlée et aucune reconnexion possible.
            connexion = _ConnexionSansRepli(origine.hote, origine.port)
            connexion.sock = sock
            ressources.callback(connexion.close)
            entetes = {"Host": origine.autorite, "Connection": "close"}
            if corps is not None:
                entetes["Content-Type"] = "application/json"
            connexion.request(methode, route, body=corps, headers=entetes)
            with connexion.getresponse() as reponse:
                if 300 <= reponse.status < 400:
                    _refuser("ollama_redirection_refusee")
                if not 200 <= reponse.status < 300:
                    _refuser("ollama_http")
                return json.loads(
                    reponse.read().decode("utf-8"), parse_constant=refuser_constante,
                    parse_float=lire_flottant_fini,
                )
    except TimeoutError:
        _refuser("ollama_delai_depasse")
    except ssl.SSLError:
        _refuser("ollama_tls")
    except OSError:
        _refuser("ollama_tls" if phase_tls else "ollama_connexion")
    except (http.client.HTTPException, ValueError, TypeError, RecursionError):
        _refuser("ollama_reponse_invalide")
