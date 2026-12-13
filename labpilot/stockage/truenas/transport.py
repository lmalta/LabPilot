"""Client WSS Sans-I/O : une adresse épinglée, aucun proxy, DNS ou suivi de redirection."""

import ipaddress
import json
import logging
import os
import re
import socket
import ssl
from contextlib import contextmanager
from dataclasses import dataclass
from time import monotonic
from urllib.parse import urlsplit

from labpilot.commun.configuration import variables_truenas
from labpilot.commun.json_strict import lire_flottant_fini, refuser_constante


_MESSAGE = 2 * 1024**2
_VOLUME = 8 * 1024**2
_MAX_APPELS = 8
_MAX_TRAMES = 512
_RESEAUX = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")))


class Echec(Exception):
    """Cause fermée, sans donnée distante."""


@dataclass(frozen=True, repr=False)
class Configuration:
    url: str
    hote: str
    port: int
    adresse: ipaddress.IPv4Address | ipaddress.IPv6Address
    utilisateur: str
    cle: str
    ca_file: str = ""

    @classmethod
    def charger(cls):
        variables = variables_truenas()
        url, ip = variables["URL"], variables["IP"]
        utilisateur, cle = variables["UTILISATEUR"], variables["CLE_API"]
        ca = variables["CA_FILE"]
        if ca and (not os.path.isabs(ca) or not ca.isprintable() or len(ca) > 4096):
            raise Echec("configuration_invalide")
        if not (url and utilisateur and cle and ip):
            raise Echec("configuration_absente")
        if (url != variables["URL_AUTORISEE"] or len(url) > 320 or not url.isascii()
                or not url.isprintable() or "%" in ip or not 1 <= len(utilisateur) <= 128
                or len(cle) > 1024 or not utilisateur.isprintable() or not cle.isprintable()
                or utilisateur != utilisateur.strip() or cle != cle.strip()):
            raise Echec("configuration_invalide")
        try:
            uri = urlsplit(url)
            adresse = ipaddress.ip_address(ip)
            port = uri.port
        except ValueError:
            raise Echec("configuration_invalide") from None
        hote = uri.hostname or ""
        autorite = f"[{hote}]" if ":" in hote else hote
        if port is not None:
            autorite += f":{port}"
        if (url != f"wss://{autorite}/api/current" or port == 0 or not hote or len(hote) > 253
                or not any(adresse in reseau for reseau in _RESEAUX)):
            raise Echec("destination_refusee")
        try:
            litterale = ipaddress.ip_address(hote)
        except ValueError:
            if (not re.search("[a-z]", hote) or any(
                not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in hote.split(".")
            )):
                raise Echec("destination_refusee") from None
        else:
            if litterale != adresse:
                raise Echec("destination_refusee")
        return cls(url, hote, port or 443, adresse, utilisateur, cle, ca)


def _protocole(url):
    try:
        from websockets.client import ClientProtocol
        from websockets.uri import parse_uri
    except ImportError:
        raise Echec("dependance_absente") from None
    # Les journaux de débogage du protocole peuvent contenir les trames d'authentification.
    journal = logging.Logger("labpilot.truenas")
    journal.disabled = True
    return ClientProtocol(parse_uri(url), max_size=_MESSAGE, logger=journal)


def _reste(fin):
    reste = fin - monotonic()
    if reste <= 0:
        raise Echec("delai_depasse")
    return reste


@contextmanager
def ouvrir(configuration):
    fin = monotonic() + 30
    protocole = _protocole(configuration.url)
    contexte = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    contexte.verify_mode = ssl.CERT_REQUIRED
    contexte.check_hostname = True
    contexte.minimum_version = ssl.TLSVersion.TLSv1_2
    contexte.hostname_checks_common_name = False
    if configuration.ca_file:
        try:
            contexte.load_verify_locations(cafile=configuration.ca_file)
        except (OSError, ValueError):
            raise Echec("tls") from None
    else:
        contexte.load_default_certs()
    ip = configuration.adresse
    famille = socket.AF_INET if ip.version == 4 else socket.AF_INET6
    ouverture = min(fin, monotonic() + 6)
    with socket.socket(famille, socket.SOCK_STREAM) as brut:
        brut.settimeout(_reste(ouverture))
        brut.connect((str(ip), configuration.port))
        pair, port = brut.getpeername()[:2]
        if ipaddress.ip_address(pair) != ip or port != configuration.port:
            raise Echec("destination_refusee")
        brut.settimeout(_reste(ouverture))
        with contexte.wrap_socket(brut, server_hostname=configuration.hote) as canal:
            session = Session(canal, protocole, fin)
            protocole.send_request(protocole.connect())
            session.recevoir(ouverture, ouverture=True)
            try:
                yield session
            finally:
                # Ne pas attendre le pair pour libérer la socket, même sur délai dépassé.
                if protocole.state.name == "OPEN":
                    try:
                        protocole.send_close(1000)
                        session.envoyer(min(fin, monotonic() + 0.5))
                    except (OSError, Echec):
                        pass


def _objet(paires):
    resultat = {}
    for cle, valeur in paires:
        if cle in resultat:
            raise ValueError("Clé JSON dupliquée.")
        resultat[cle] = valeur
    return resultat


class Session:
    def __init__(self, canal, protocole, fin):
        self.canal = canal
        self.protocole = protocole
        self.fin = fin
        self.octets = self.trames = self.appels = 0

    def envoyer(self, fin):
        for bloc in self.protocole.data_to_send():
            if not bloc:
                raise Echec("protocole_invalide")
            self.canal.settimeout(_reste(fin))
            self.canal.sendall(bloc)

    def recevoir(self, fin, *, ouverture=False):
        contenu = bytearray()
        debut = True
        termine = False
        while not termine:
            self.envoyer(fin)
            if self.octets >= _VOLUME:
                raise Echec("limite_collecte")
            self.canal.settimeout(_reste(fin))
            bloc = self.canal.recv(min(16384, _VOLUME - self.octets))
            if not bloc:
                raise Echec("connexion")
            self.octets += len(bloc)
            self.protocole.receive_data(bloc)
            if self.protocole.handshake_exc or self.protocole.parser_exc:
                raise Echec("protocole_invalide")
            for evenement in self.protocole.events_received():
                self.trames += 1
                if self.trames > _MAX_TRAMES:
                    raise Echec("limite_collecte")
                if ouverture:
                    if (termine or getattr(evenement, "status_code", None) != 101
                            or self.protocole.state.name != "OPEN"):
                        raise Echec("protocole_invalide")
                    termine = True
                    continue
                op = evenement.opcode.name
                if op in ("PING", "PONG"):
                    continue
                if termine or op != ("TEXT" if debut else "CONT"):
                    raise Echec("protocole_invalide")
                debut = False
                contenu.extend(evenement.data)
                if len(contenu) > _MESSAGE:
                    raise Echec("limite_collecte")
                termine = evenement.fin
        _reste(fin)
        return contenu

    def echanger(self, methode, parametres):
        from .api import verifier_appel

        verifier_appel(methode, parametres, self.appels)
        if self.appels >= _MAX_APPELS:
            raise Echec("limite_collecte")
        self.appels += 1
        fin = min(self.fin, monotonic() + 6)
        demande = {"jsonrpc": "2.0", "id": self.appels, "method": methode, "params": parametres}
        self.protocole.send_text(json.dumps(demande, allow_nan=False).encode())
        brut = self.recevoir(fin)
        try:
            reponse = json.loads(brut.decode("utf-8"), object_pairs_hook=_objet,
                                 parse_constant=refuser_constante, parse_float=lire_flottant_fini)
        except (ValueError, RecursionError):
            raise Echec("json_invalide") from None
        _reste(fin)
        if (type(reponse) is not dict or reponse.get("jsonrpc") != "2.0"
                or type(reponse.get("id")) is not int or reponse["id"] != self.appels
                or ("result" in reponse) == ("error" in reponse)):
            raise Echec("protocole_invalide")
        if "error" in reponse:
            erreur = reponse["error"]
            if (type(erreur) is not dict or type(erreur.get("code")) is not int
                    or type(erreur.get("message")) is not str):
                raise Echec("protocole_invalide")
            raise Echec("methode_indisponible" if erreur["code"] == -32601 else "erreur_rpc")
        return reponse["result"]
