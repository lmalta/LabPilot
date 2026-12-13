"""Collecte en lecture seule du réseau visible depuis le processus LabPilot."""

import json
import os
import selectors
import subprocess
import time
from contextlib import suppress

from labpilot.commun.json_strict import lire_flottant_fini, refuser_constante
from .reseau_contrats import (
    _adresses_locales,
    _entier,
    _interface,
    _lien_local,
    _objet,
    _rattachement_adresse,
    _route,
    construire_resultat_reseau,
)


_COMMANDES = {
    "interfaces": ("ip", "-j", "-details", "link", "show"),
    "adresses": ("ip", "-j", "address", "show"),
    "routes_ipv4": ("ip", "-j", "-4", "route", "show", "table", "all"),
    "routes_ipv6": ("ip", "-j", "-6", "route", "show", "table", "all"),
}
_DELAI_SECONDES = 2
_DELAI_NETTOYAGE_SECONDES = 0.2
_PLAFOND_OCTETS = 1024 * 1024
_ETATS_OPERATIONNELS = {
    "UP": "actif",
    "DOWN": "inactif",
    "LOWERLAYERDOWN": "lien_inactif",
    "DORMANT": "dormant",
    "TESTING": "test",
    "NOTPRESENT": "absent",
    "UNKNOWN": "inconnu",
}
_TYPES_VIRTUELS = frozenset({
    "dummy", "geneve", "gre", "gretap", "ifb", "ip6gre", "ip6tnl", "ipip",
    "ipvlan", "macvlan", "macvtap", "sit", "tap", "tun", "veth", "vrf", "vxlan",
    "wireguard",
})
_BUS_MATERIELS = ("pci", "platform", "usb")


def etat_reseau_local() -> dict:
    """Collecte les quatre sources indépendamment et applique le contrat réseau."""
    sections = {}
    liens = {}
    liens_complets = False
    for nom, commande in _COMMANDES.items():
        donnees, diagnostic = _lire_commande(commande)
        if diagnostic:
            sections[nom] = {"etat": "indisponible", "diagnostics": [diagnostic]}
            continue

        if nom == "interfaces":
            section = _extraire_interfaces(donnees)
            liens = {ligne["index"]: ligne["nom"] for ligne in section["lignes"]}
            liens_complets = section["nombre_rejets"] == 0
        elif nom == "adresses":
            section = _extraire_adresses(donnees, liens, liens_complets)
        else:
            version = 4 if nom == "routes_ipv4" else 6
            section = _projeter_lignes(donnees, lambda ligne: _normaliser_route(ligne, version))
        sections[nom] = section
    return construire_resultat_reseau("etat_reseau_local", {}, sections)


def _lire_commande(commande):
    echeance = time.monotonic() + _DELAI_SECONDES
    try:
        processus = subprocess.Popen(
            commande, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, shell=False,
        )
    except OSError:
        return None, "commande_indisponible"

    try:
        sortie, diagnostic = _lire_stdout(processus.stdout, echeance)
        if diagnostic:
            return None, diagnostic
        delai = max(0, echeance - time.monotonic())
        if processus.wait(timeout=delai) != 0:
            return None, "sortie_invalide"
    except OSError:
        return None, "sortie_invalide"
    except subprocess.TimeoutExpired:
        return None, "delai_depasse"
    finally:
        _nettoyer_processus(processus)

    try:
        lignes = json.loads(
            sortie.decode("utf-8"), parse_constant=refuser_constante,
            parse_float=lire_flottant_fini,
        )
    except (ValueError, RecursionError):
        return None, "json_invalide"
    if not isinstance(lignes, list):
        return None, "structure_invalide"
    return lignes, None


def _nettoyer_processus(processus):
    processus.stdout.close()
    if processus.poll() is None:
        with suppress(ProcessLookupError):
            processus.kill()
        # Popen.__exit__ appellerait wait() sans délai après la fermeture du pipe.
        with suppress(subprocess.TimeoutExpired):
            processus.wait(timeout=_DELAI_NETTOYAGE_SECONDES)


def _lire_stdout(stdout, echeance):
    sortie = bytearray()
    fd = stdout.fileno()
    with selectors.DefaultSelector() as selecteur:
        selecteur.register(fd, selectors.EVENT_READ)
        while True:
            reste = echeance - time.monotonic()
            if reste <= 0 or not selecteur.select(reste):
                return None, "delai_depasse"
            disponible = _PLAFOND_OCTETS - len(sortie)
            bloc = os.read(fd, min(65536, disponible + 1))
            if not bloc:
                return sortie, None
            if len(bloc) > disponible:
                return None, "limite_depassee"
            sortie.extend(bloc)


def _section(lignes, nombre_rejets):
    return {"etat": "connu", "lignes": lignes, "nombre_rejets": nombre_rejets}


def _projeter_lignes(donnees, projeter):
    lignes = []
    rejets = 0
    for ligne in donnees:
        try:
            lignes.append(projeter(ligne))
        except ValueError:
            rejets += 1
    return _section(lignes, rejets)


def _extraire_interfaces(donnees):
    noms = {}
    index_dupliques = set()
    for ligne in donnees:
        try:
            ligne = _objet(ligne)
            index = _entier(ligne.get("ifindex"), 1)
            nom = _interface(ligne.get("ifname"))
        except ValueError:
            continue
        if index in noms:
            index_dupliques.add(index)
        noms[index] = nom
    for index in index_dupliques:
        del noms[index]

    return _projeter_lignes(donnees, lambda ligne: _normaliser_interface(ligne, noms))


def _normaliser_interface(ligne, noms):
    ligne = _objet(ligne)
    index = _entier(ligne.get("ifindex"), 1)
    nom = _interface(ligne.get("ifname"))
    if noms.get(index) != nom:
        raise ValueError("Index d’interface absent ou en double.")

    drapeaux = ligne.get("flags")
    if drapeaux is not None and (
        not isinstance(drapeaux, list) or not all(isinstance(d, str) for d in drapeaux)
    ):
        raise ValueError("Drapeaux d’interface invalides.")
    lien = _objet(ligne["linkinfo"]) if "linkinfo" in ligne else {}
    type_lien = lien.get("info_kind")
    if type_lien is not None and not isinstance(type_lien, str):
        raise ValueError("Type de lien invalide.")
    type_adresse = ligne.get("link_type")
    if type_adresse is not None and not isinstance(type_adresse, str):
        raise ValueError("Type d’adresse de lien invalide.")
    if type_adresse == "loopback" or "LOOPBACK" in (drapeaux or []):
        type_interface = "loopback"
    elif type_lien in ("bridge", "bond", "vlan"):
        type_interface = type_lien
    elif type_lien in _TYPES_VIRTUELS:
        type_interface = "virtuelle"
    elif type_lien is None and type_adresse == "ether" and ligne.get("parentbus") in _BUS_MATERIELS:
        type_interface = "physique"
    else:
        type_interface = None

    operationnel = ligne.get("operstate")
    if operationnel is not None and not isinstance(operationnel, str):
        raise ValueError("État opérationnel invalide.")
    mac = ligne.get("address")
    if type_interface == "loopback" or type_adresse not in (None, "ether"):
        mac = {"etat": "non_applicable"}

    return _lien_local({
        "index": index,
        "nom": nom,
        "mac": mac,
        "type": type_interface,
        "actif_administratif": None if drapeaux is None else "UP" in drapeaux,
        "etat_operationnel": _ETATS_OPERATIONNELS.get(operationnel),
        "parent": _reference_lien(ligne, "link", "link_index", noms),
        "maitre": _reference_lien(ligne, "master", "master_index", noms),
    })


def _reference_lien(ligne, champ, champ_index, noms):
    reference = ligne.get(champ)
    if champ == "link" and ligne.get("link_netnsid") is not None:
        return None
    if isinstance(reference, str):
        return _interface(reference)
    if reference is None:
        reference = ligne.get(champ_index)
    return noms.get(_entier(reference, 1)) if reference is not None else None


def _extraire_adresses(donnees, liens, liens_complets):
    lignes = []
    rejets = 0
    for interface in donnees:
        try:
            interface = _objet(interface)
            adresses = interface.get("addr_info")
            if not isinstance(adresses, list):
                raise ValueError("Liste d’adresses invalide.")
            index = _entier(interface.get("ifindex"), 1)
            nom = interface.get("ifname")
            if nom is not None:
                _interface(nom)
            rattachement = _rattachement_adresse(index, nom, liens, liens_complets)
        except ValueError:
            rejets += 1
            continue

        section = _projeter_lignes(
            adresses, lambda ligne: _normaliser_adresse(ligne, index, nom, rattachement)
        )
        lignes.extend(section["lignes"])
        rejets += section["nombre_rejets"]
    return _section(lignes, rejets)


def _normaliser_adresse(ligne, index, nom, rattachement):
    ligne = _objet(ligne)
    portee = ligne.get("scope")
    if portee is not None and not isinstance(portee, str):
        raise ValueError("Portée d’adresse invalide.")
    resultat = _adresses_locales({
        "index": index,
        "nom_interface_observe": nom,
        "rattachement": rattachement,
        "adresse": ligne.get("local"),
        "prefixe": ligne.get("prefixlen"),
        "portee": portee if portee in ("global", "site", "link", "host", "nowhere") else None,
    })
    famille = {"ipv4": "inet", "ipv6": "inet6"}
    if "family" in ligne and ligne["family"] != famille[resultat["famille"]]:
        raise ValueError("Famille d’adresse incohérente.")
    return resultat


def _normaliser_route(ligne, version):
    ligne = _objet(ligne)
    destination = ligne.get("dst")
    if destination == "default":
        destination = "0.0.0.0/0" if version == 4 else "::/0"

    if "nexthops" in ligne:
        sauts = ligne["nexthops"]
        if not isinstance(sauts, list):
            raise ValueError("Liste de sauts invalide.")
    elif ligne.keys() & {"dev", "gateway", "via"}:
        sauts = [ligne]
    else:
        sauts = None if "nhid" in ligne else []
    reference = {"reference_nexthop": ligne["nhid"]} if "nhid" in ligne else {}

    # iproute2 omet les types unicast et la table main avec ces options.
    return _route({
        "destination": destination,
        "table": ligne.get("table", "main"),
        "type": ligne.get("type", "unicast"),
        "metrique": ligne.get("metric"),
        "sauts": None if sauts is None else [_normaliser_saut(saut) for saut in sauts],
        **reference,
    }, version)


def _normaliser_saut(ligne):
    ligne = _objet(ligne)
    passerelle = ligne.get("gateway")
    if passerelle is None and "via" in ligne:
        passerelle = _objet(ligne["via"]).get("host")
    if passerelle is None and "nhid" not in ligne:
        passerelle = {"etat": "non_applicable"}
    return {"interface": ligne.get("dev"), "passerelle": passerelle, "poids": ligne.get("weight")}
