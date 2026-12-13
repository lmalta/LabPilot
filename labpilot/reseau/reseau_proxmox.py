"""Inventaire en lecture seule du réseau d'un nœud Proxmox visible."""

import ipaddress
import re
from collections import Counter
from dataclasses import dataclass

from labpilot.agent import tools
from labpilot.proxmox.proxmox_http import ErreurProxmox, TransportProxmox
from .reseau_contrats import (
    _MODELES_QEMU,
    _activite_noeud,
    _adresse,
    _cle_interface_invitee_canonique,
    _entier,
    _interface,
    _interface_invitee,
    _interface_noeud,
    _interface_observee,
    _ip,
    _mac,
    _mac_eligible,
    _noeud,
    _objet,
    _vlan,
    construire_resultat_reseau,
    valider_parametres_reseau,
)


_OUTIL = "inventaire_reseau_noeud_proxmox"
_OUTIL_INVITE = "inventaire_reseau_invite_proxmox"
_INVENTAIRE_CLUSTER = "/api2/json/cluster/resources"
_TYPES = {
    "eth": "physique",
    "alias": "virtuelle",
    "OVSPort": "virtuelle",
    "OVSIntPort": "virtuelle",
    "vnet": "virtuelle",
    "bridge": "bridge",
    "OVSBridge": "bridge",
    "bond": "bond",
    "OVSBond": "bond",
    "vlan": "vlan",
}
_NON_APPLICABLE = {"etat": "non_applicable"}
_INDISPONIBLE = {"etat": "indisponible"}


def inventaire_reseau_noeud_proxmox(noeud: str) -> dict:
    """Collecte la configuration déclarée et l'activité signalée d'un seul nœud."""
    arguments = valider_parametres_reseau(_OUTIL, {"noeud": noeud})
    noeud = arguments["noeud"]
    try:
        transport = _transport_proxmox()
        ressources = transport.lire_donnees(_INVENTAIRE_CLUSTER, methode="GET")
        _verifier_noeud(noeud, ressources)
        reponse = transport.lire_donnees(f"/api2/json/nodes/{noeud}/network", methode="GET")
        if not isinstance(reponse, list):
            raise ErreurProxmox("structure_invalide")
    except ErreurProxmox as erreur:
        indisponible = {"etat": "indisponible", "diagnostics": [erreur.code]}
        sections = {"configuration": indisponible, "activite": indisponible}
    else:
        sections = _extraire_sections(reponse)
    return construire_resultat_reseau(_OUTIL, arguments, sections)


def _verifier_noeud(noeud, ressources):
    if not isinstance(ressources, list):
        raise ErreurProxmox("structure_invalide")
    trouves = []
    for ressource in ressources:
        if not isinstance(ressource, dict):
            raise ErreurProxmox("structure_invalide")
        if ressource.get("type") == "node" and ressource.get("node") == noeud:
            trouves.append(ressource)
    if not trouves:
        raise RuntimeError("Le nœud demandé ne figure pas dans l’inventaire Proxmox visible.")
    if len(trouves) != 1:
        raise ErreurProxmox("structure_invalide")
    if trouves[0].get("status") == "offline":
        raise RuntimeError("Le nœud Proxmox demandé est signalé hors ligne.")


def _extraire_sections(reponse):
    sections = {
        nom: {"etat": "connu", "lignes": [], "nombre_rejets": 0}
        for nom in ("configuration", "activite")
    }
    identifiees = []
    for ligne in reponse:
        try:
            ligne = _objet(ligne)
            nom = _interface(ligne.get("iface"))
        except ValueError:
            for section in sections.values():
                section["nombre_rejets"] += 1
        else:
            identifiees.append((nom, ligne))

    occurrences = Counter(nom for nom, _ in identifiees)
    references = {}
    configuration = sections["configuration"]
    activite = sections["activite"]
    relations_par_nom = {}
    for nom, ligne in identifiees:
        # Les noms en double et leurs alias comptent dans les ambiguïtés,
        # même si leurs lignes ne peuvent pas figurer dans le résultat.
        references.setdefault(nom, []).append(nom)
        alias, alias_valides = _alias_interfaces(ligne.get("altnames"))
        for autre in alias - {nom}:
            references.setdefault(autre, []).append(nom)

        if occurrences[nom] != 1:
            configuration["nombre_rejets"] += 1
            activite["nombre_rejets"] += 1
            continue

        try:
            activite["lignes"].append(_activite_noeud({"nom": nom, "actif": _activite(ligne)}))
        except ValueError:
            activite["nombre_rejets"] += 1
        if not alias_valides:
            configuration["nombre_rejets"] += 1
            continue
        try:
            normalisee, relations, rejets_adresses = _configuration_interface(nom, ligne)
            configuration["lignes"].append(_interface_noeud(normalisee))
        except ValueError:
            configuration["nombre_rejets"] += 1
        else:
            configuration["nombre_rejets"] += rejets_adresses
            relations_par_nom[nom] = relations

    for interface in configuration["lignes"]:
        relations = relations_par_nom[interface["nom"]]
        if relations is not None:
            relations_uniques = {}
            for type_relation, cible in relations:
                relation = _relation(type_relation, cible, references, relations_par_nom)
                cle = (relation["type"], relation["cible"], relation["etat"])
                relations_uniques[cle] = relation
            interface["relations"] = {"etat": "connu", "valeur": list(relations_uniques.values())}
    return sections


def _configuration_interface(nom, ligne):
    type_source = ligne.get("type")
    if type_source is not None and not isinstance(type_source, str):
        raise ValueError("Type d’interface Proxmox invalide.")
    type_interface = _TYPES.get(type_source)
    ports = _references_interfaces(ligne, "bridge_ports", "ovs_ports")
    membres = _references_interfaces(ligne, "slaves", "ovs_bonds")
    parent = ligne.get("vlan-raw-device")
    adresses = []
    rejets_adresses = 0
    for version in (4, 6):
        try:
            adresse = _adresse_declaree(ligne, version)
        except ValueError:
            rejets_adresses += 1
        else:
            if adresse is not None:
                adresses.append(adresse)
    passerelles = [
        _ip(ligne[cle], version)
        for cle, version in (("gateway", 4), ("gateway6", 6))
        if ligne.get(cle) is not None
    ]

    relations = None
    if ports is not None or membres is not None or parent is not None:
        relations = [
            (type_relation, cible)
            for type_relation, cibles in (
                ("port", ports or []), ("membre", membres or []),
                ("parent", [parent] if parent is not None else []),
            )
            for cible in cibles
        ]

    return {
        "nom": nom,
        "type": type_interface,
        "vlan": _identifiant_vlan(ligne),
        "ports": _champ_topologie(ports, type_interface, "bridge"),
        "membres": _champ_topologie(membres, type_interface, "bond"),
        "parent": _champ_topologie(parent, type_interface, "vlan"),
        "adresses": adresses or ({"etat": "indisponible"} if rejets_adresses else None),
        "passerelles": passerelles or None,
    }, relations, rejets_adresses


def _champ_topologie(valeur, type_interface, type_attendu):
    if valeur is None and type_interface is not None and type_interface != type_attendu:
        return _NON_APPLICABLE
    return valeur


def _references_interfaces(ligne, *champs):
    listes = [_noms_interfaces(ligne[champ]) for champ in champs if ligne.get(champ) is not None]
    return sorted({nom for liste in listes for nom in liste}) if listes else None


def _identifiant_vlan(ligne):
    identifiants = {
        _vlan(_entier_decimal_proxmox(ligne[champ], 4))
        for champ in ("vlan-id", "ovs_tag", "bridge-access")
        if ligne.get(champ) is not None
    }
    if len(identifiants) > 1:
        raise ValueError("Plusieurs identifiants VLAN distincts pour un champ unique.")
    return next(iter(identifiants), None)


def _entier_decimal_proxmox(valeur, largeur):
    if isinstance(valeur, str) and 1 <= len(valeur) <= largeur and re.fullmatch(r"[0-9]+", valeur):
        return int(valeur)
    return valeur


def _alias_interfaces(valeur):
    if valeur is None:
        return set(), True
    if not isinstance(valeur, list):
        return set(), False

    alias = set()
    valides = True
    for nom in valeur:
        try:
            alias.add(_interface(nom))
        except ValueError:
            valides = False
    return alias, valides


def _noms_interfaces(valeur):
    if valeur is None:
        return None
    if isinstance(valeur, str):
        if any(c.isspace() and c not in " \t" for c in valeur):
            raise ValueError("Séparateur d’interfaces Proxmox invalide.")
        texte = valeur.strip(" \t")
        valeur = [] if texte in ("", "none") else re.split(r"[, \t]+", texte)
    elif not isinstance(valeur, list):
        raise ValueError("Liste d’interfaces Proxmox invalide.")
    return sorted({_interface(nom) for nom in valeur})


def _adresse_declaree(ligne, version):
    suffixe = "" if version == 4 else "6"
    cidr = ligne.get("cidr" + suffixe)
    if cidr is None:
        adresse = ligne.get("address" + suffixe)
        masque = ligne.get("netmask" + suffixe)
        if adresse is None and masque is None:
            return None
        if adresse is None or masque is None:
            raise ValueError("Adresse déclarée ou préfixe manquant.")
        adresse = _ip(adresse, version)
    else:
        if not isinstance(cidr, str) or cidr.count("/") != 1:
            raise ValueError("Adresse déclarée sans préfixe valide.")
        adresse, masque = cidr.split("/")
        adresse = _ip(adresse, version)

    if version == 6:
        masque = _entier_decimal_proxmox(masque, 3)
        if type(masque) is not int:
            raise ValueError("Préfixe IPv6 Proxmox invalide.")
    if type(masque) is int:
        masque = str(masque)
    if not isinstance(masque, str) or not re.fullmatch(r"[0-9.]{1,15}", masque):
        raise ValueError("Masque de réseau Proxmox invalide.")
    try:
        prefixe = ipaddress.ip_interface(f"{adresse}/{masque}").network.prefixlen
    except ValueError:
        prefixe = None
    if prefixe is None:
        raise ValueError("Masque de réseau Proxmox invalide.")
    return _adresse({"adresse": adresse, "prefixe": prefixe})


def _activite(ligne):
    actif = ligne.get("active")
    if type(actif) is int and actif in (0, 1):
        return bool(actif)
    if actif is not None and type(actif) is not bool:
        raise ValueError("Activité Proxmox invalide.")
    return actif


def _relation(type_relation, cible, references, interfaces):
    candidats = references.get(cible, [])
    resolue = len(candidats) == 1 and candidats[0] in interfaces
    return {
        "type": type_relation,
        "cible": candidats[0] if resolue else cible,
        "etat": "resolue" if resolue else "non_resolue",
    }


def _transport_proxmox():
    return TransportProxmox(
        tools.PROXMOX_URL, tools.PROXMOX_TOKEN_ID, tools.PROXMOX_TOKEN_SECRET,
        tools.PROXMOX_CA_FILE,
    )


def inventaire_reseau_invite_proxmox(vmid: int, observer: bool = False) -> dict:
    """Consulte la configuration courante et, sur demande, les interfaces observées."""
    arguments = valider_parametres_reseau(_OUTIL_INVITE, {"vmid": vmid, "observer": observer})

    vmid = arguments["vmid"]
    try:
        transport = _transport_proxmox()
        ressources = transport.lire_donnees(_INVENTAIRE_CLUSTER, methode="GET")
    except ErreurProxmox as erreur:
        # Sans cible résolue, le contrat invité ne permet pas de construire un résultat.
        message = str(ErreurProxmox(erreur.code))
    else:
        cible = _resoudre_invite(vmid, ressources)
        section, rejets_mac, _ = _lire_configuration_invite(transport, cible)
        sections = {"configuration": section}
        correspondances = None
        if observer:
            observation, macs_observees = _observer_invite(
                transport, cible.chemin, cible.type_invite, cible.etat,
            )
            sections["observation"] = observation
            macs_rejetees = Counter(mac for macs in rejets_mac.values() for mac in macs)
            correspondances = _correler_invite(section, observation, macs_rejetees, macs_observees)
        return construire_resultat_reseau(
            _OUTIL_INVITE, arguments, sections, correspondances=correspondances,
            type_invite=cible.type_invite, noeud_invite=cible.noeud,
        )
    raise RuntimeError(message)


@dataclass(frozen=True)
class _CibleInvite:
    vmid: int
    type_invite: str
    noeud: str
    etat: str | None

    def __post_init__(self):
        _entier(self.vmid, 1)
        if self.type_invite not in ("qemu", "lxc"):
            raise RuntimeError("Le type de machine Proxmox n’est pas pris en charge.")
        _noeud(self.noeud)
        if self.etat not in ("running", "stopped"):
            object.__setattr__(self, "etat", None)

    @property
    def chemin(self):
        return f"/api2/json/nodes/{self.noeud}/{self.type_invite}/{self.vmid}"


def _resoudre_invite(vmid, ressources):
    """Résout une cible à partir d’un inventaire fourni par l’appelant."""
    _entier(vmid, 1)
    if not isinstance(ressources, list) or any(not isinstance(ligne, dict) for ligne in ressources):
        raise RuntimeError("L’inventaire Proxmox a une structure invalide.")
    # Inclure les représentations mal typées du VMID recherché dans la détection
    # d'ambiguïté. Seul un entier peut ensuite servir à valider la cible.
    cibles = [ligne for ligne in ressources if ligne.get("vmid") in (vmid, str(vmid))]
    if not cibles:
        raise RuntimeError("La machine demandée ne figure pas dans l’inventaire Proxmox visible.")
    if len(cibles) != 1:
        raise RuntimeError("Le VMID demandé est ambigu dans l’inventaire Proxmox.")
    cible = cibles[0]
    return _CibleInvite(cible["vmid"], cible.get("type"), cible.get("node"), cible.get("status"))


def _lire_configuration_invite(transport, cible):
    """Lit une configuration courante sans consulter l’inventaire du cluster."""
    try:
        configuration = transport.lire_donnees(f"{cible.chemin}/config?current=1", methode="GET")
        if not isinstance(configuration, dict):
            raise ErreurProxmox("structure_invalide")
    except ErreurProxmox as erreur:
        return {"etat": "indisponible", "diagnostics": [erreur.code]}, {}, {}
    return _extraire_configuration_invite(configuration, cible.type_invite)


def _extraire_configuration_invite(configuration, type_invite):
    lignes = []
    rejets = 0
    rejets_mac = {}
    liens_declares = {}
    for cle, valeur in configuration.items():
        if not re.fullmatch(r"net[0-9]+", cle):
            continue
        try:
            if type_invite == "qemu":
                _cle_interface_invitee_canonique(cle)
            proprietes = _proprietes_interface_invitee(valeur, type_invite)
            normalisee = _normaliser_interface_invitee(cle, proprietes, type_invite)
            lignes.append(_interface_invitee(normalisee, type_invite))
        except ValueError:
            rejets += 1
            macs = _macs_configuration_rejetee(valeur, type_invite)
            if macs:
                rejets_mac[cle] = macs
        else:
            liens_declares[cle] = _link_down_declare(proprietes.get("link_down"))
    diagnostics = []
    if type_invite == "qemu":
        rejets += _completer_cloud_init(configuration, lignes)
        diagnostic = _diagnostic_cicustom(configuration.get("cicustom", ""))
        if diagnostic:
            diagnostics.append(diagnostic)
    section = {"etat": "connu", "lignes": lignes, "nombre_rejets": rejets, "diagnostics": diagnostics}
    return section, rejets_mac, liens_declares


def _macs_configuration_rejetee(valeur, type_invite):
    if not isinstance(valeur, str):
        return set()
    cles_mac = {"macaddr", *_MODELES_QEMU} if type_invite == "qemu" else {"hwaddr"}
    proprietes = (partie.partition("=") for partie in valeur.split(","))
    return _macs_valides(
        contenu for nom, separateur, contenu in proprietes if separateur and nom in cles_mac
    )


def _link_down_declare(valeur):
    if valeur is None:
        return None
    valeur = valeur.lower()
    if valeur in ("1", "on", "yes", "true"):
        return True
    if valeur in ("0", "off", "no", "false"):
        return False
    return _INDISPONIBLE


def _occurrences_mac_invite(cible, section, rejets_mac, liens_declares):
    """Renvoie les occurrences et les pertes propres à la projection d’audit."""
    bilan = {
        "occurrences_rejetees": 0,
        "liens_invalides": sum(lien == _INDISPONIBLE for lien in liens_declares.values()),
        "diagnostics": [],
    }
    if section["etat"] != "connu":
        return [], bilan

    identite = {
        "vmid": cible.vmid, "type": cible.type_invite, "noeud": cible.noeud,
        "etat": {"running": "actif", "stopped": "arrete"}.get(cible.etat),
    }
    occurrences = []
    for ligne in section["lignes"]:
        mac = ligne["mac"]["valeur"]
        if not _mac_eligible(mac):
            continue
        try:
            cle = _cle_interface_invitee_canonique(ligne["cle"])
        except ValueError:
            bilan["occurrences_rejetees"] += 1
            continue
        occurrences.append({
            **identite, "interface": cle, "mac": mac, "qualite": "validee",
            "bridge": ligne["bridge"], "vlan": ligne["vlan"], "trunks": ligne["trunk"],
            "link_down": liens_declares[cle],
        })
    for cle, macs in rejets_mac.items():
        admissibles = {mac for mac in macs if _mac_eligible(mac)}
        try:
            _cle_interface_invitee_canonique(cle)
        except ValueError:
            bilan["occurrences_rejetees"] += len(admissibles)
            continue
        occurrences.extend(
            {**identite, "interface": cle, "mac": mac, "qualite": "indice_ligne_rejetee"}
            for mac in admissibles
        )
    nombre = bilan["occurrences_rejetees"] + bilan["liens_invalides"]
    if nombre:
        bilan["diagnostics"].append({
            "source": "configuration_courante", "code": "structure_invalide",
            "vmid": cible.vmid, "nombre": nombre,
        })
    return sorted(occurrences, key=lambda ligne: (ligne["interface"], ligne["mac"])), bilan


def _proprietes_interface_invitee(valeur, type_invite):
    if not isinstance(valeur, str) or not valeur or not valeur.isprintable():
        raise ValueError("Configuration d’interface invitée invalide.")
    proprietes = {}
    for partie in valeur.split(","):
        cle, separateur, contenu = partie.partition("=")
        if not separateur and type_invite == "qemu" and cle in _MODELES_QEMU:
            nouvelles = {"model": cle}
        elif separateur and contenu and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", cle):
            if type_invite == "qemu" and cle in _MODELES_QEMU:
                nouvelles = {"model": cle, "macaddr": contenu}
            else:
                nouvelles = {cle: contenu}
        else:
            raise ValueError("Propriété d’interface invitée invalide.")
        if proprietes.keys() & nouvelles.keys():
            raise ValueError("Propriété d’interface invitée dupliquée ou contradictoire.")
        proprietes.update(nouvelles)
    return proprietes


def _normaliser_interface_invitee(cle, proprietes, type_invite):
    ligne = {
        "cle": cle,
        "bridge": proprietes.get("bridge"),
        "vlan": _entier_decimal_proxmox(proprietes.get("tag"), 4),
        "trunk": _trunks_invite(proprietes.get("trunks"), type_invite),
    }
    if type_invite == "qemu":
        return {
            **ligne, "modele": proprietes.get("model"), "mac": proprietes.get("macaddr"),
            "nom": _NON_APPLICABLE,
        }

    adresses = []
    passerelles = []
    for version, suffixe in ((4, ""), (6, "6")):
        mode, adresse = _adresse_invitee(proprietes.get("ip" + suffixe), version)
        ligne[f"mode_ipv{version}"] = mode
        if adresse is not None:
            adresses.append(adresse)
        if "gw" + suffixe in proprietes:
            passerelles.append(_ip(proprietes["gw" + suffixe], version))
    return {
        **ligne, "nom": proprietes.get("name"), "mac": proprietes.get("hwaddr"),
        "type_interface": proprietes.get("type"),
        "adresses": adresses or None, "passerelles": passerelles or None,
        "source_configuration_ip": (
            "configuration_lxc" if proprietes.keys() & {"ip", "ip6", "gw", "gw6"} else None
        ),
    }


def _diagnostic_cicustom(valeur):
    """Valide les références déclarées sans résoudre le stockage ni lire les snippets."""
    if valeur == "":
        return None
    try:
        proprietes = _proprietes_interface_invitee(valeur, "cicustom")
    except ValueError:
        return "cloud_init_personnalisation_invalide"
    if proprietes.keys() - {"user", "meta", "vendor", "network"}:
        return "cloud_init_personnalisation_invalide"
    for reference in proprietes.values():
        volume = re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]*[A-Za-z0-9]:snippets/([^/]+)", reference)
        if volume is None or volume[1] in (".", ".."):
            return "cloud_init_personnalisation_invalide"
    return "cloud_init_reseau_personnalise" if "network" in proprietes else None


def _completer_cloud_init(configuration, lignes):
    """Associe les déclarations IP aux cartes acceptées par indice uniquement."""
    cartes = {ligne["cle"][3:]: ligne for ligne in lignes}
    indices_cartes = Counter(
        cle[3:].lstrip("0") or "0" for cle in configuration if re.fullmatch(r"net[0-9]+", cle)
    )
    cles_ip = {}
    rejets = 0
    for cle in configuration:
        if not cle.startswith("ipconfig"):
            continue
        suffixe = cle[len("ipconfig"):]
        if not re.fullmatch(r"[0-9]+", suffixe):
            rejets += 1
            continue
        indice = suffixe.lstrip("0") or "0"
        cles_ip.setdefault(indice, []).append(cle)

    for indice, cles in cles_ip.items():
        ligne = cartes.get(indice)
        if ligne is None:
            rejets += len(cles)
            continue
        ligne["source_configuration_ip"] = "cloud_init"
        if cles != [f"ipconfig{indice}"] or indices_cartes[indice] != 1:
            rejets += len(cles)
            ligne.update(_champs_ip_indisponibles())
            continue

        champs, rejet = _configuration_cloud_init(configuration[cles[0]])
        ligne.update(champs)
        rejets += rejet
    return rejets


def _champs_ip_indisponibles():
    return {
        champ: _INDISPONIBLE for champ in ("mode_ipv4", "mode_ipv6", "adresses", "passerelles")
    }


def _configuration_cloud_init(valeur):
    try:
        # Une déclaration vide ne matérialise aucun des défauts du générateur.
        proprietes = {} if valeur == "" else _proprietes_interface_invitee(valeur, "ipconfig")
        if proprietes.keys() - {"ip", "ip6", "gw", "gw6"}:
            raise ValueError("Propriété Cloud-Init non prise en charge.")
    except ValueError:
        return _champs_ip_indisponibles(), 1

    champs = {}
    adresses = []
    passerelles = []
    adresse_rejetee = False
    passerelle_rejetee = False
    for version, suffixe in ((4, ""), (6, "6")):
        try:
            mode, adresse = _adresse_invitee(proprietes.get("ip" + suffixe), version)
            # Les formats CIDRv4 et CIDRv6 de Proxmox exigent un préfixe supérieur à 7.
            if adresse is not None and adresse["prefixe"] < 8:
                raise ValueError("Préfixe Cloud-Init invalide.")
        except ValueError:
            mode, adresse = _INDISPONIBLE, None
            adresse_rejetee = True
        champs[f"mode_ipv{version}"] = mode
        if adresse is not None:
            adresses.append(adresse)
        passerelle = proprietes.get("gw" + suffixe)
        if passerelle is not None:
            try:
                if mode != "statique":
                    raise ValueError("Une passerelle Cloud-Init exige une adresse statique.")
                passerelles.append(_ip(passerelle, version))
            except ValueError:
                passerelle_rejetee = True

    champs["adresses"] = adresses or (_INDISPONIBLE if adresse_rejetee else None)
    champs["passerelles"] = passerelles or (_INDISPONIBLE if passerelle_rejetee else None)
    return champs, int(adresse_rejetee or passerelle_rejetee)


def _trunks_invite(valeur, type_invite):
    if valeur is None:
        return None
    ids = set()
    for element in valeur.split(";"):
        debut, separateur, fin = element.partition("-")
        minimum = _vlan(_entier_decimal_proxmox(debut, 4))
        if not separateur:
            ids.add(minimum)
            continue
        if type_invite != "qemu":
            raise ValueError("Les plages VLAN ne sont pas prises en charge pour LXC.")
        maximum = _vlan(_entier_decimal_proxmox(fin, 4))
        if minimum > maximum:
            raise ValueError("Plage de VLAN inversée.")
        ids.update(range(minimum, maximum + 1))
    return sorted(ids)


def _adresse_invitee(valeur, version):
    if valeur is None:
        return None, None
    if valeur == "dhcp":
        return "dhcp", None
    if valeur == "manual":
        return "manuel", None
    if version == 6 and valeur == "auto":
        return "auto", None
    adresse, separateur, prefixe = valeur.partition("/")
    if not separateur:
        raise ValueError("Le préfixe de l’adresse invitée est requis.")
    return "statique", _adresse({
        "adresse": _ip(adresse, version),
        "prefixe": _entier_decimal_proxmox(prefixe, 3),
    })


def _macs_valides(valeurs):
    macs = set()
    for valeur in valeurs:
        try:
            macs.add(_mac(valeur))
        except ValueError:
            continue
    return macs


def _observer_invite(transport, base, type_invite, etat):
    if etat == "stopped":
        return {"etat": "non_applicable"}, Counter()
    if etat != "running":
        return {"etat": "inconnu"}, Counter()

    qemu = type_invite == "qemu"
    route = "agent/network-get-interfaces" if qemu else "interfaces"
    try:
        reponse = transport.lire_donnees(f"{base}/{route}", methode="GET")
        if qemu:
            if not isinstance(reponse, dict):
                raise ErreurProxmox("structure_invalide")
            reponse = reponse.get("result")
            if isinstance(reponse, dict) and isinstance(reponse.get("error"), dict):
                classe = reponse["error"].get("class")
                code = (
                    "route_non_supportee" if classe in ("Unsupported", "CommandDisabled")
                    else "agent_indisponible"
                )
                return {"etat": "indisponible", "diagnostics": [code]}, Counter()
        if not isinstance(reponse, list):
            raise ErreurProxmox("structure_invalide")
    except ErreurProxmox as erreur:
        return {"etat": "indisponible", "diagnostics": [erreur.code]}, Counter()

    lignes = []
    macs = Counter()
    noms = Counter(ligne.get("name") for ligne in reponse
                   if isinstance(ligne, dict) and isinstance(ligne.get("name"), str))
    rejets = 0
    for brute in reponse:
        try:
            ligne = _objet(brute)
            champs_mac = ("hardware-address",) if qemu else ("hardware-address", "hwaddr")
            macs_ligne = _macs_valides(ligne.get(champ) for champ in champs_mac)
            macs.update(macs_ligne)
            nom = _interface(ligne.get("name"))
            if noms[nom] != 1 or len(macs_ligne) > 1:
                raise ValueError("Identité observée ambiguë.")
            for champ in champs_mac:
                if ligne.get(champ) is not None:
                    _mac(ligne[champ])
            mac = next(iter(macs_ligne), None)
        except ValueError:
            rejets += 1
            continue
        adresses, rejets_adresses = _adresses_observees(ligne, qemu)
        rejets += rejets_adresses
        lignes.append(_interface_observee({"nom": nom, "mac": mac, "adresses": adresses}))
    return {"etat": "connu", "lignes": lignes, "nombre_rejets": rejets}, macs


def _adresse_observee(adresse, prefixe, version):
    adresse = _ip(adresse, version)
    ip = ipaddress.ip_address(adresse)
    portee = None
    if ip.is_loopback:
        portee = "host"
    elif ip.is_link_local:
        portee = "link"
    return _adresse({"adresse": adresse, "prefixe": prefixe, "portee": portee})


def _adresses_observees(ligne, qemu):
    if "ip-addresses" in ligne:
        entrees = ligne["ip-addresses"]
        if not isinstance(entrees, list):
            return None, 1
        adresses = []
        rejets = 0
        familles = {"ipv4": 4, "ipv6": 6} if qemu else {"inet": 4, "inet6": 6}
        for entree in entrees:
            try:
                entree = _objet(entree)
                famille = entree.get("ip-address-type")
                if not isinstance(famille, str) or famille not in familles:
                    raise ValueError("Famille observée invalide.")
                adresses.append(_adresse_observee(entree.get("ip-address"), entree.get("prefix"), familles[famille]))
            except ValueError:
                rejets += 1
        return (None if rejets and not adresses else adresses), rejets

    adresses = []
    rejets = 0
    if not qemu:
        for champ, version in (("inet", 4), ("inet6", 6)):
            if champ not in ligne:
                continue
            try:
                valeur = ligne[champ]
                if not isinstance(valeur, str):
                    raise ValueError("Adresse observée invalide.")
                adresse, _, prefixe = valeur.partition("/")
                adresses.append(_adresse_observee(adresse, _entier_decimal_proxmox(prefixe, 3), version))
            except ValueError:
                rejets += 1
    return adresses or None, rejets


def _correler_invite(configuration, observation, macs_rejetees, macs_observees):
    if configuration["etat"] != "connu" or observation["etat"] != "connu":
        return None

    macs_declarees = macs_rejetees + Counter(
        ligne["mac"]["valeur"] for ligne in configuration["lignes"] if ligne["mac"]["valeur"] is not None
    )
    ambigues = {
        mac for mac in macs_declarees.keys() & macs_observees.keys()
        if _mac_eligible(mac) and (macs_declarees[mac] > 1 or macs_observees[mac] > 1)
    }
    if ambigues:
        observation.setdefault("diagnostics", []).append("correspondance_ambigue")

    if any(section["nombre_rejets"] and not section["lignes"] for section in (configuration, observation)):
        return None

    par_mac = {}
    for ligne in observation["lignes"]:
        mac = ligne["mac"]["valeur"]
        if _mac_eligible(mac):
            par_mac.setdefault(mac, []).append(ligne["nom"])

    correspondances = []
    for ligne in configuration["lignes"]:
        mac = ligne["mac"]["valeur"]
        noms = par_mac.get(mac, [])
        etat = "non_resolue"
        if noms:
            etat = "ambigue" if mac in ambigues else "etablie"
        correspondances.append({"cle": ligne["cle"], "etat": etat, "interfaces_observees": noms})
    return correspondances
