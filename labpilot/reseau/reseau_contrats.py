"""Contrats des outils réseau, indépendants des sources de collecte.

Les futurs collecteurs fourniront des lignes déjà structurées, regroupées par
section. La projection ci-dessous constitue la frontière avant le pont Python.
"""

import ipaddress
import json
import re
from collections import Counter
from typing import Literal


StatutCollecte = Literal["complete", "partielle", "indisponible"]
EtatInformation = Literal["connu", "inconnu", "indisponible", "non_applicable", "non_demande"]
ETATS_INFORMATION = frozenset({"connu", "inconnu", "indisponible", "non_applicable", "non_demande"})

_DIAGNOSTICS_CLOUD_INIT = frozenset({
    "cloud_init_reseau_personnalise", "cloud_init_personnalisation_invalide",
})

CODES_DIAGNOSTIC = frozenset({
    "commande_indisponible", "sortie_invalide", "limite_depassee",
    "configuration_absente", "configuration_invalide", "ca_absente", "ca_invalide",
    "connexion", "delai_depasse", "tls", "redirection", "authentification",
    "permissions", "http", "json_invalide", "structure_invalide",
    "route_non_supportee", "agent_indisponible", "correspondance_ambigue", "lignes_rejetees",
    "nexthop_non_resolu", "instantanes_incoherents",
}) | _DIAGNOSTICS_CLOUD_INIT

_LOCAL = "etat_reseau_local"
_NOEUD = "inventaire_reseau_noeud_proxmox"
_INVITE = "inventaire_reseau_invite_proxmox"
_IDENTIFIANT = re.compile(r"[A-Za-z0-9_.-]+")
_INTERFACE = re.compile(r"[A-Za-z0-9_.:-]+")
_MAC = re.compile(r"(?:[a-fA-F0-9]{2}:){5}[a-fA-F0-9]{2}")


_MODELES_QEMU = frozenset({
    "e1000", "e1000-82540em", "e1000-82544gc", "e1000-82545em", "e1000e",
    "i82551", "i82557b", "i82559er", "ne2k_isa", "ne2k_pci", "pcnet", "rtl8139",
    "virtio", "vmxnet3",
})


def valider_parametres_reseau(outil: str, arguments: dict) -> dict:
    """Valide les arguments avant toute opération et applique les valeurs par défaut."""
    if not isinstance(arguments, dict):
        raise ValueError("Les paramètres réseau doivent former un objet.")
    if outil == _LOCAL and not arguments:
        return {}
    if outil == _NOEUD and set(arguments) == {"noeud"}:
        return {"noeud": _noeud(arguments["noeud"])}
    if outil == _INVITE and "vmid" in arguments and arguments.keys() <= {"vmid", "observer"}:
        return {
            "vmid": _entier(arguments["vmid"], 1),
            "observer": _booleen(arguments.get("observer", False)),
        }
    raise ValueError("Paramètres de l’outil réseau invalides.")


def construire_resultat_reseau(
    outil: str, arguments: dict, sections: dict, *,
    type_invite: str | None = None, noeud_invite: str | None = None,
    correspondances: list | None = None,
) -> dict:
    """Projette les champs autorisés et calcule le statut des sources demandées.

    Le type invité doit être résolu par Python à partir de l'inventaire Proxmox.
    Les erreurs de validation restent des ValueError compatibles avec le pont.
    """
    parametres = valider_parametres_reseau(outil, arguments)
    if outil == _LOCAL:
        cible = {"type": "hote_labpilot", "portee": "espace_reseau_du_processus"}
        specifications = _SECTIONS_LOCALES
    elif outil == _NOEUD:
        cible = {"type": "noeud_proxmox", "noeud": parametres["noeud"]}
        specifications = _SECTIONS_NOEUD
    else:
        type_invite = _choix(type_invite, ("qemu", "lxc"))
        cible = {
            "type": type_invite, "vmid": parametres["vmid"], "noeud": _noeud(noeud_invite),
        }
        source = "qemu_guest_agent" if type_invite == "qemu" else "proxmox_interfaces_lxc"
        specifications = {
            "configuration": (
                "proxmox_config_courante", "declaree", lambda ligne: _interface_invitee(ligne, type_invite),
            ),
            "observation": (source, "observee", _interface_observee),
        }

    if outil != _INVITE and correspondances is not None:
        raise ValueError("Les correspondances sont réservées aux interfaces invitées.")
    if not isinstance(sections, dict) or sections.keys() - specifications.keys():
        raise ValueError("Sections du résultat réseau invalides.")

    if outil == _INVITE and not parametres["observer"]:
        if "observation" in sections:
            raise ValueError("L’observation de l’invité n’a pas été demandée.")
        sections = {**sections, "observation": {"etat": "non_demande"}}

    if sections.keys() != specifications.keys():
        raise ValueError("Sections du résultat réseau incomplètes.")

    resultat = {}
    diagnostics = []
    etats = []
    avec_limitation = False
    for nom, (source, nature, projeter) in specifications.items():
        section = _objet(sections[nom])
        etat = _choix(section.get("etat"), ETATS_INFORMATION)
        observation_facultative = nom == "observation" and outil == _INVITE
        if etat == "non_demande" and not (observation_facultative and not parametres["observer"]):
            raise ValueError("Une section demandée ne peut pas être marquée non demandée.")
        if etat == "non_applicable" and not observation_facultative:
            raise ValueError("État non applicable invalide pour cette section réseau.")

        lignes = section.get("lignes")
        if etat == "connu":
            valeur = _liste(lignes, projeter, cle=_ordre_ligne)
        elif lignes is not None:
            raise ValueError("Une section réseau sans donnée connue doit être vide.")
        else:
            valeur = None

        codes = set(_liste(section.get("diagnostics", []), _code_diagnostic))
        nombre_rejets = _entier(section.get("nombre_rejets", 0))
        limitation_cloud_init = bool(codes & _DIAGNOSTICS_CLOUD_INIT)
        if limitation_cloud_init:
            if outil != _INVITE or type_invite != "qemu" or nom != "configuration":
                raise ValueError("Diagnostic Cloud-Init réservé à la configuration QEMU.")
            avec_limitation = True
        if codes & {"lignes_rejetees", "nexthop_non_resolu", "instantanes_incoherents"}:
            raise ValueError("Ce diagnostic réseau est dérivé des données projetées.")
        if outil == _LOCAL and valeur:
            limitations = _limitations_locales(nom, valeur, resultat.get("interfaces"))
            codes.update(limitations)
            avec_limitation |= bool(limitations)
        if nombre_rejets:
            if etat != "connu":
                raise ValueError("Le rejet de lignes exige une source ayant répondu.")
            codes.add("lignes_rejetees")
            avec_limitation = True
            if not valeur:
                etat, valeur = "indisponible", None
        if etat == "indisponible" and not codes:
            raise ValueError("Une section réseau indisponible exige un diagnostic.")
        if etat in ("non_demande", "non_applicable") and codes:
            raise ValueError("Diagnostics invalides pour cette section réseau.")
        diagnostics.extend({
            "section": nom, "source": source, "code": code,
            **({"nombre": nombre_rejets} if code == "lignes_rejetees" else {}),
        } for code in sorted(codes))
        resultat[nom] = {
            "etat": etat, "source": source, "nature": nature, "lignes": valeur,
            "nombre_rejets": nombre_rejets,
        }
        if etat not in ("non_applicable", "non_demande"):
            etats.append("indisponible" if limitation_cloud_init and not valeur else etat)

    statut: StatutCollecte = "indisponible"
    if not avec_limitation and all(etat == "connu" for etat in etats):
        statut = "complete"
    elif "connu" in etats:
        statut = "partielle"
    reponse = {"statut": statut, "cible": cible, "sections": resultat, "diagnostics": diagnostics}
    if outil == _INVITE:
        reponse["correspondances"] = _correspondances_invite(
            correspondances, resultat["configuration"], resultat["observation"]
        )
    return reponse


def _objet(valeur):
    if not isinstance(valeur, dict):
        raise ValueError("Une donnée réseau doit former un objet.")
    return valeur


def _json_canonique(valeur):
    return json.dumps(valeur, sort_keys=True, allow_nan=False)


def _ordre_ligne(ligne):
    # Une ligne invitée a une clé netN, et son nom éventuel est une information qualifiée.
    identifiant = ligne["cle"] if "cle" in ligne else ligne.get("nom", "")
    return (
        ligne.get("index", 0), identifiant, ligne.get("destination", ""), _json_canonique(ligne),
    )


def _liste(valeur, projeter, *, cle=_json_canonique):
    if not isinstance(valeur, list):
        raise ValueError("Une collection réseau doit former une liste.")
    return sorted((projeter(element) for element in valeur), key=cle)


def _choix(valeur, choix):
    if not isinstance(valeur, str) or valeur not in choix:
        raise ValueError("Valeur réseau hors du contrat.")
    return valeur


def _code_diagnostic(valeur):
    return _choix(valeur, CODES_DIAGNOSTIC)


def _nom(valeur, motif, longueur):
    if (
        not isinstance(valeur, str)
        or not 1 <= len(valeur) <= longueur
        or valeur in (".", "..")
        or not motif.fullmatch(valeur)
    ):
        raise ValueError("Identifiant réseau invalide.")
    return valeur


def _noeud(valeur):
    return _nom(valeur, _IDENTIFIANT, 253)


def _interface(valeur):
    return _nom(valeur, _INTERFACE, 64)


def _entier(valeur, minimum=0, maximum=2**53 - 1):
    if type(valeur) is not int or not minimum <= valeur <= maximum:
        raise ValueError("Entier réseau hors limites.")
    return valeur


def _booleen(valeur):
    if type(valeur) is not bool:
        raise ValueError("Un booléen réseau est attendu.")
    return valeur


def _mac(valeur):
    if not isinstance(valeur, str) or not _MAC.fullmatch(valeur):
        raise ValueError("Adresse MAC invalide.")
    return valeur.lower()


def _mac_eligible(mac):
    """Indique si une MAC déjà normalisée peut identifier une interface."""
    return mac is not None and mac != "00:00:00:00:00:00" and not (int(mac[:2], 16) & 1)


def _ip(valeur, version=None):
    if not isinstance(valeur, str) or len(valeur) > 45 or "%" in valeur:
        raise ValueError("Adresse IP invalide.")
    try:
        adresse = ipaddress.ip_address(valeur)
    except ValueError:
        adresse = None
    if adresse is None or (version is not None and adresse.version != version):
        raise ValueError("Adresse IP invalide.")
    return str(adresse)


def _adresse(ligne):
    ligne = _objet(ligne)
    adresse = _ip(ligne.get("adresse"))
    version = ipaddress.ip_address(adresse).version
    return {
        "adresse": adresse,
        "famille": f"ipv{version}",
        "prefixe": _entier(ligne.get("prefixe"), 0, 32 if version == 4 else 128),
        **_champs(ligne, portee=lambda v: _choix(v, ("global", "site", "link", "host", "nowhere"))),
    }


def _information(valeur, valider):
    if isinstance(valeur, dict):
        etat = _choix(valeur.get("etat"), ETATS_INFORMATION)
        valeur = valeur.get("valeur")
    else:
        etat = "inconnu" if valeur is None else "connu"

    if etat == "connu":
        valeur = valider(valeur)
    elif valeur is not None:
        raise ValueError("Une information réseau non connue ne doit pas porter de valeur.")
    return {"etat": etat, "valeur": valeur}


def _champs(ligne, **validateurs):
    """Sélectionne les champs facultatifs et qualifie leur disponibilité."""
    return {nom: _information(ligne.get(nom), valider) for nom, valider in validateurs.items()}


def _vlan(valeur):
    return _entier(valeur, 1, 4094)


def _lien_local(ligne):
    ligne = _objet(ligne)
    return {
        "index": _entier(ligne.get("index"), 1),
        "nom": _interface(ligne.get("nom")),
        **_champs(
            ligne,
            mac=_mac,
            type=lambda v: _choix(v, ("physique", "virtuelle", "bridge", "bond", "vlan", "loopback")),
            actif_administratif=_booleen,
            etat_operationnel=lambda v: _choix(
                v, ("actif", "inactif", "lien_inactif", "dormant", "test", "absent", "inconnu")
            ),
            parent=_interface,
            maitre=_interface,
        ),
    }


def _adresses_locales(ligne):
    ligne = _objet(ligne)
    nom = ligne.get("nom_interface_observe")
    if nom is not None:
        nom = _interface(nom)
    rattachement = _choix(ligne.get("rattachement", "non_verifiable"), (
        "confirme", "absent_instantane_liens", "index_et_nom_incoherents", "non_verifiable",
    ))
    if rattachement in ("confirme", "index_et_nom_incoherents") and nom is None:
        raise ValueError("Le rattachement indiqué exige un nom d’interface observé.")
    return {
        "index": _entier(ligne.get("index"), 1),
        "nom_interface_observe": nom,
        "rattachement": rattachement,
        **_adresse(ligne),
    }


def _limitations_locales(nom, lignes, interfaces):
    if nom in ("routes_ipv4", "routes_ipv6") and any(ligne["sauts"] is None for ligne in lignes):
        return {"nexthop_non_resolu"}
    if nom != "adresses":
        return set()

    lignes_liens = interfaces["lignes"] or []
    occurrences = Counter(ligne["index"] for ligne in lignes_liens)
    liens = {
        ligne["index"]: ligne["nom"] for ligne in lignes_liens if occurrences[ligne["index"]] == 1
    }
    liens_complets = (
        interfaces["etat"] == "connu" and interfaces["nombre_rejets"] == 0
        and len(liens) == len(lignes_liens)
    )
    incoherence = False
    for ligne in lignes:
        etat = ligne["rattachement"]
        attendu = _rattachement_adresse(ligne["index"], ligne["nom_interface_observe"], liens, liens_complets)
        if etat != attendu:
            raise ValueError("Rattachement d’adresse incompatible avec les instantanés.")
        incoherence |= etat in ("absent_instantane_liens", "index_et_nom_incoherents")
    return {"instantanes_incoherents"} if incoherence else set()


def _rattachement_adresse(index, nom, liens, liens_complets):
    if index in liens and nom is not None:
        return "confirme" if liens[index] == nom else "index_et_nom_incoherents"
    if index not in liens and liens_complets:
        return "absent_instantane_liens"
    return "non_verifiable"


def _route(ligne, version):
    ligne = _objet(ligne)
    destination = ligne.get("destination")
    if not isinstance(destination, str) or len(destination) > 49 or "%" in destination:
        raise ValueError("Destination réseau invalide.")
    try:
        reseau = ipaddress.ip_network(destination)
    except ValueError:
        reseau = None
    if reseau is None or reseau.version != version:
        raise ValueError("Destination réseau invalide.")

    def saut(valeur):
        valeur = _objet(valeur)
        return _champs(valeur, interface=_interface, passerelle=_ip, poids=_entier)

    reference = {}
    if "reference_nexthop" in ligne:
        reference["reference_nexthop"] = _entier(ligne["reference_nexthop"], 1, 2**32 - 1)
    if "sauts" not in ligne or (ligne["sauts"] is None and not reference):
        raise ValueError("Des sauts non résolus exigent une référence nexthop valide.")
    sauts = None if ligne["sauts"] is None else _liste(ligne["sauts"], saut)

    table = ligne.get("table")
    return {
        "famille": f"ipv{version}",
        "destination": str(reseau),
        "table": _entier(table, 0, 2**32 - 1) if type(table) is int else _interface(table),
        "sauts": sauts,
        **reference,
        **_champs(
            ligne,
            metrique=_entier,
            type=lambda v: _choix(v, (
                "unicast", "local", "broadcast", "blackhole", "unreachable", "prohibit",
                "throw", "multicast", "anycast", "nat",
            )),
        ),
    }


def _interface_noeud(ligne):
    ligne = _objet(ligne)
    return {
        "nom": _interface(ligne.get("nom")),
        **_champs(
            ligne,
            type=lambda v: _choix(v, ("physique", "virtuelle", "bridge", "bond", "vlan")),
            vlan=_vlan,
            ports=lambda v: _liste(v, _interface),
            membres=lambda v: _liste(v, _interface),
            parent=_interface,
            adresses=lambda v: _liste(v, _adresse),
            passerelles=lambda v: _liste(v, _ip),
            relations=lambda v: _liste(v, _relation_noeud),
        ),
    }


def _relation_noeud(ligne):
    ligne = _objet(ligne)
    return {
        "type": _choix(ligne.get("type"), ("port", "membre", "parent")),
        "cible": _interface(ligne.get("cible")),
        "etat": _choix(ligne.get("etat"), ("resolue", "non_resolue")),
        "source": "proxmox_noeud",
    }


def _cle_interface_invitee(cle):
    if not isinstance(cle, str) or not re.fullmatch(r"net[0-9]{1,4}", cle):
        raise ValueError("Clé d’interface invitée invalide.")
    return cle


def _cle_interface_invitee_canonique(cle):
    cle = _cle_interface_invitee(cle)
    if cle != f"net{int(cle[3:])}":
        raise ValueError("Clé d’interface invitée non canonique.")
    return cle


def _champ_declare_invite(ligne, champ, valider, applicable):
    brut = ligne.get(champ)
    if not applicable and brut is None:
        return {"etat": "non_applicable", "valeur": None}
    information = _information(brut, valider)
    if not applicable and information["etat"] != "non_applicable":
        raise ValueError("Champ déclaré incompatible avec le type d’invité.")
    return information


def _interface_invitee(ligne, type_invite):
    ligne = _objet(ligne)
    qemu = type_invite == "qemu"
    champs_ip = _champs(
        ligne,
        adresses=lambda v: _liste(v, _adresse),
        mode_ipv4=lambda v: _choix(v, ("statique", "dhcp", "manuel")),
        mode_ipv6=lambda v: _choix(v, ("statique", "dhcp", "manuel", "auto")),
        passerelles=lambda v: _liste(v, _ip, cle=lambda ip: (":" in ip, ip)),
        source_configuration_ip=lambda v: _choix(v, ("cloud_init" if qemu else "configuration_lxc",)),
    )
    if qemu and champs_ip["source_configuration_ip"]["etat"] != "connu" and any(
        champs_ip[champ]["etat"] == "connu"
        for champ in ("adresses", "mode_ipv4", "mode_ipv6", "passerelles")
    ):
        raise ValueError("Les données IP QEMU déclarées exigent une provenance Cloud-Init.")
    return {
        "cle": _cle_interface_invitee(ligne.get("cle")),
        "modele": _champ_declare_invite(
            ligne, "modele", lambda v: _choix(v, _MODELES_QEMU), qemu
        ),
        "type_interface": _champ_declare_invite(
            ligne, "type_interface", lambda v: _choix(v, ("veth",)), not qemu
        ),
        **_champs(
            ligne, nom=_interface, bridge=_interface, mac=_mac, vlan=_vlan,
            trunk=lambda v: _liste(v, _vlan),
        ),
        **champs_ip,
    }


def _interface_observee(ligne):
    ligne = _objet(ligne)
    return {
        "nom": _interface(ligne.get("nom")),
        **_champs(ligne, mac=_mac, adresses=lambda v: _liste(v, _adresse)),
    }


def _activite_noeud(ligne):
    ligne = _objet(ligne)
    return {"nom": _interface(ligne.get("nom")), **_champs(ligne, actif=_booleen)}


def _correspondances_invite(lignes, configuration, observation):
    resultat = {
        "etat": "non_renseignee",
        "source_configuration": configuration["source"],
        "source_observation": observation["source"],
        "lignes": None,
    }
    if observation["etat"] != "connu":
        resultat["etat"] = "absence_observation"
    if lignes is None:
        return resultat
    if configuration["etat"] != "connu" or observation["etat"] != "connu":
        raise ValueError("La corrélation exige des interfaces déclarées et observées.")

    cles_declarees = {ligne["cle"] for ligne in configuration["lignes"]}
    noms_observes = {ligne["nom"] for ligne in observation["lignes"]}

    def projeter(ligne):
        ligne = _objet(ligne)
        etat = _choix(ligne.get("etat"), ("etablie", "ambigue", "non_resolue"))
        cle = _cle_interface_invitee(ligne.get("cle"))
        noms = _liste(ligne.get("interfaces_observees"), _interface)
        if cle not in cles_declarees or not set(noms) <= noms_observes:
            raise ValueError("Une correspondance réseau référence une interface absente.")
        if len(set(noms)) != len(noms) or (
            (etat == "etablie" and len(noms) != 1)
            or (etat == "ambigue" and len(noms) < 1)
            or (etat == "non_resolue" and noms)
        ):
            raise ValueError("Candidats incompatibles avec l’état de la correspondance.")
        return {"cle": cle, "etat": etat, "interfaces_observees": noms}

    projetees = _liste(lignes, projeter, cle=_ordre_ligne)
    if len({ligne["cle"] for ligne in projetees}) != len(projetees):
        raise ValueError("Correspondances déclarées en double.")
    etablies = [
        ligne["interfaces_observees"][0] for ligne in projetees if ligne["etat"] == "etablie"
    ]
    if len(set(etablies)) != len(etablies):
        raise ValueError("Une interface observée a plusieurs correspondances établies.")
    return {**resultat, "etat": "renseignee", "lignes": projetees}


_SECTIONS_LOCALES = {
    "interfaces": ("ip_link", "observee", _lien_local),
    "adresses": ("ip_address", "observee", _adresses_locales),
    "routes_ipv4": ("ip_route_ipv4", "observee", lambda ligne: _route(ligne, 4)),
    "routes_ipv6": ("ip_route_ipv6", "observee", lambda ligne: _route(ligne, 6)),
}

_SECTIONS_NOEUD = {
    "configuration": ("proxmox_noeud", "declaree", _interface_noeud),
    "activite": ("proxmox_noeud", "observee", _activite_noeud),
}
