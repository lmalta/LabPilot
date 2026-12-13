import os
import ssl
import platform
import subprocess
import math
import json
import urllib.error
import urllib.request
from urllib.parse import urlencode, urlsplit
from datetime import datetime, timedelta
from http.client import HTTPException
from labpilot.commun.configuration import (
    HOME_ASSISTANT_URL,
    HOME_ASSISTANT_TOKEN,
    PROXMOX_URL,
    PROXMOX_TOKEN_ID,
    PROXMOX_TOKEN_SECRET,
)
from labpilot.ollama.ollama_securite import _echanger, _refuser, preparer_connexion
from labpilot.proxmox.proxmox_http import ErreurProxmox, TransportProxmox
from labpilot.securite.security_connectors import (
    identifier_systeme,
    connecteur_disponible,
    executer_connecteur_securite,
)

from labpilot.securite.debian_security_connector import (
    auditer_paquets_debian_proxmox,
)

from labpilot.securite.security_contracts import (
    STATUTS_CVE_AUTORISES,
    valider_resultat_connecteur_cve,
    finaliser_resultat_connecteur_cve,
)

PROXMOX_CA_FILE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "certs",
    "proxmox-root-ca.pem",
)

def adapter_resultat_nvd_cve(
    resultat_nvd: dict,
    produit: str,
    version: str,
) -> dict:
    """Convertit une réponse NVD historique vers le contrat commun."""
    if (
        not isinstance(produit, str)
        or not produit.strip()
        or not isinstance(version, str)
        or not version.strip()
    ):
        erreur_nvd = (
            resultat_nvd.get("erreur")
            if isinstance(resultat_nvd, dict)
            else None
        )
        erreur = (
            erreur_nvd.strip()
            if isinstance(erreur_nvd, str) and erreur_nvd.strip()
            else "parametres_invalides"
        )

        return finaliser_resultat_connecteur_cve(
            {
                "produit": produit,
                "version_detectee": version,
                "source": "NVD",
                "disponible": False,
                "erreur": erreur,
                "resultats": [],
            },
            erreur_secours=erreur,
        )

    resultat = {
        "produit": produit,
        "version_detectee": version,
        "source": "NVD",
        "disponible": False,
        "erreur": None,
        "resultats": [],
    }

    if not isinstance(resultat_nvd, dict):
        resultat["erreur"] = "reponse_invalide"
        return finaliser_resultat_connecteur_cve(resultat)

    if resultat_nvd.get("disponible") is not True:
        erreur = resultat_nvd.get("erreur")
        resultat["erreur"] = (
            erreur.strip()
            if isinstance(erreur, str) and erreur.strip()
            else "source_indisponible"
        )
        return finaliser_resultat_connecteur_cve(resultat)

    cves = resultat_nvd.get("cve")
    if not isinstance(cves, list):
        resultat["erreur"] = "reponse_invalide"
        return finaliser_resultat_connecteur_cve(resultat)

    avis_normalises = []
    for cve in cves:
        if not isinstance(cve, dict):
            resultat["erreur"] = "reponse_invalide"
            return finaliser_resultat_connecteur_cve(resultat)

        identifiant = cve.get("id")
        if not isinstance(identifiant, str) or not identifiant.strip():
            resultat["erreur"] = "reponse_invalide"
            return finaliser_resultat_connecteur_cve(resultat)

        references = cve.get("references", [])
        if not isinstance(references, list) or any(
            not isinstance(reference, str) for reference in references
        ):
            resultat["erreur"] = "reponse_invalide"
            return finaliser_resultat_connecteur_cve(resultat)

        configurations = cve.get("configurations", [])
        if (
            not isinstance(configurations, list)
            or any(not isinstance(configuration, dict) for configuration in configurations)
        ):
            resultat["erreur"] = "reponse_invalide"
            return finaliser_resultat_connecteur_cve(resultat)

        preuves_structurees = [
            {
                "source": "NVD",
                "type": "reference",
                "valeur": reference,
                "contexte": {
                    "identifiant_cve": identifiant,
                },
            }
            for reference in references
            if reference.strip()
        ]

        avis_normalises.append({
            "identifiant": identifiant,
            "configurations": configurations,
            "versions_affectees": [],
            "version_corrigee": None,
            "statut": "candidate",
            "preuve": references,
            "preuves_structurees": preuves_structurees,
            "date_verification": datetime.now().astimezone().date().isoformat(),
        })

    resultat["disponible"] = True
    resultat["resultats"] = avis_normalises

    return finaliser_resultat_connecteur_cve(resultat)


def heure_actuelle() -> str:
    return datetime.now().astimezone().isoformat()


def heure_dans(minutes: int) -> str:
    return (datetime.now().astimezone() + timedelta(minutes=minutes)).isoformat()


def etat_systeme() -> dict:
    memoire = {}

    with open("/proc/meminfo") as fichier:
        for ligne in fichier:
            nom, valeur = ligne.split(":", 1)
            memoire[nom] = int(valeur.strip().split()[0])

    return {
        "nom_machine": platform.node(),
        "systeme": platform.system(),
        "version_noyau": platform.release(),
        "architecture": platform.machine(),
        "nombre_cpu": os.cpu_count(),
        "memoire_totale_mo": round(memoire["MemTotal"] / 1024),
        "memoire_disponible_mo": round(memoire["MemAvailable"] / 1024),
        "load_average_1min": os.getloadavg()[0],
        "load_average_5min": os.getloadavg()[1],
        "load_average_15min": os.getloadavg()[2],
    }


def etat_gpu() -> list[dict]:
    commande = [
        "nvidia-smi",
        "--query-gpu=index,name,memory.total,memory.used,memory.free,"
        "utilization.gpu,temperature.gpu,power.draw",
        "--format=csv,noheader,nounits",
    ]

    resultat = subprocess.run(
        commande,
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
    )

    gpu = []

    for ligne in resultat.stdout.strip().splitlines():
        valeurs = [valeur.strip() for valeur in ligne.split(",")]

        gpu.append(
            {
                "index": int(valeurs[0]),
                "nom": valeurs[1],
                "memoire_totale_mo": int(valeurs[2]),
                "memoire_utilisee_mo": int(valeurs[3]),
                "memoire_disponible_mo": int(valeurs[4]),
                "utilisation_gpu_pourcent": int(valeurs[5]),
                "temperature_c": int(valeurs[6]),
                "consommation_w": float(valeurs[7]),
            }
        )

    return gpu


def _noms_modeles_ollama(reponse):
    modeles = reponse.get("models") if isinstance(reponse, dict) else None
    if not isinstance(modeles, list) or any(
        not isinstance(modele, dict) or not isinstance(modele.get("name"), str)
        for modele in modeles
    ):
        _refuser("ollama_reponse_invalide")
    return [modele["name"] for modele in modeles]


def etat_ollama() -> dict:
    # Le client conversationnel importe lui-même le catalogue de ce module.
    from labpilot.ollama.ollama import valider_configuration_ollama

    origine = valider_configuration_ollama()
    plan = preparer_connexion(origine)
    reponse = _echanger(origine, plan, "version", delai=5)
    version = reponse.get("version") if isinstance(reponse, dict) else None
    if not isinstance(version, str):
        _refuser("ollama_reponse_invalide")

    modeles = _noms_modeles_ollama(_echanger(origine, plan, "tags", delai=5))
    modeles_actifs = _noms_modeles_ollama(_echanger(origine, plan, "ps", delai=5))
    return {
        "disponible": True,
        "version": version,
        "modeles": modeles,
        "modeles_actifs": modeles_actifs,
    }


class _RedirectionsHomeAssistantInterdites(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

    def http_error_302(self, req, fp, code, msg, headers):
        try:
            return super().http_error_302(req, fp, code, msg, headers)
        except ValueError:
            # Une destination mal formée reste une redirection refusée.
            raise urllib.error.HTTPError(req.full_url, code, msg, headers, fp) from None

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def _erreur_home_assistant(code, message):
    # Le catalogue publie le nom exact de la classe d'exception.
    erreur = RuntimeError(message)
    erreur.code = code
    return erreur


def _client_home_assistant(adresse, jeton):
    if not adresse or not jeton:
        raise RuntimeError(
            "La configuration Home Assistant est absente."
        )

    try:
        url = urlsplit(adresse)
        port = url.port
    except ValueError:
        raise RuntimeError("L'URL de Home Assistant est invalide.") from None

    if (
        url.scheme not in ("http", "https")
        or not url.hostname
        or port == 0
        or url.username is not None
        or "\\" in adresse
        or "?" in adresse
        or "#" in adresse
        or any(c.isspace() or not c.isprintable() for c in adresse)
    ):
        raise RuntimeError("L'URL de Home Assistant est invalide.")

    base_url = adresse.rstrip("/")
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _RedirectionsHomeAssistantInterdites(),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()) if url.scheme == "https"
        else urllib.request.HTTPHandler(),
    )

    def requete_api(chemin: str):
        if chemin not in ("/api/", "/api/config", "/api/states"):
            raise ValueError("Route Home Assistant interdite.")
        try:
            requete = urllib.request.Request(
                f"{base_url}{chemin}",
                headers={
                    "Authorization": f"Bearer {jeton}",
                    "Content-Type": "application/json",
                },
            )
            with opener.open(requete, timeout=10) as reponse:
                return json.load(reponse)
        except urllib.error.HTTPError as erreur:
            erreur.close()
            if 300 <= erreur.code < 400:
                message = "Redirection HTTP refusée pour Home Assistant."
            elif erreur.code == 401:
                message = "Authentification Home Assistant refusée (HTTP 401)."
            elif erreur.code == 403:
                message = "Permissions Home Assistant insuffisantes (HTTP 403)."
            else:
                message = "Erreur HTTP lors de la consultation de Home Assistant."
            code = {401: "authentification", 403: "permissions"}.get(erreur.code, "http")
            raise _erreur_home_assistant(code, message) from None
        except urllib.error.URLError as erreur:
            if isinstance(erreur.reason, ssl.SSLError):
                raise _erreur_home_assistant("tls", "Erreur TLS Home Assistant.") from None
            if isinstance(erreur.reason, TimeoutError):
                raise RuntimeError("Délai de réponse Home Assistant dépassé.") from None
            raise RuntimeError("Connexion à Home Assistant impossible.") from None
        except ssl.SSLError:
            raise _erreur_home_assistant("tls", "Erreur TLS Home Assistant.") from None
        except TimeoutError:
            raise RuntimeError("Délai de réponse Home Assistant dépassé.") from None
        except (OSError, HTTPException):
            raise RuntimeError("Connexion à Home Assistant impossible.") from None
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
            raise RuntimeError("Réponse JSON Home Assistant invalide.") from None
        except ValueError:
            raise RuntimeError("Requête Home Assistant invalide.") from None

    return requete_api


def etat_home_assistant() -> dict:
    requete_api = _client_home_assistant(HOME_ASSISTANT_URL, HOME_ASSISTANT_TOKEN)
    configuration = requete_api("/api/config")
    if not isinstance(configuration, dict):
        raise RuntimeError("Structure de la configuration Home Assistant invalide.")

    version = configuration.get("version")
    if not isinstance(version, str) or not version.strip():
        raise RuntimeError("Version de Home Assistant absente ou invalide.")

    entites = requete_api("/api/states")
    if not isinstance(entites, list):
        raise RuntimeError("Structure de la liste des entités Home Assistant invalide.")

    domaines_entites = []
    for entite in entites:
        if not isinstance(entite, dict):
            raise RuntimeError("Structure d'une entité Home Assistant invalide.")
        entity_id = entite.get("entity_id")
        if not isinstance(entity_id, str):
            raise RuntimeError("Identifiant d'entité Home Assistant absent ou invalide.")
        domaine, _, identifiant = entity_id.partition(".")
        if not domaine.strip() or not identifiant.strip():
            raise RuntimeError("Identifiant d'entité Home Assistant invalide.")
        domaines_entites.append(domaine)

    domaines = {}
    for domaine in domaines_entites:
        domaines[domaine] = domaines.get(domaine, 0) + 1

    return {
        "disponible": True,
        "version": version,
        "nombre_entites": len(entites),
        "entites_par_domaine": dict(sorted(domaines.items())),
    }


def _nombre_proxmox_valide(valeur, nom_champ):
    """Vérifie qu'une valeur numérique fournie par Proxmox est valide."""
    if valeur is None:
        return

    if (
        isinstance(valeur, bool)
        or not isinstance(valeur, (int, float))
        or not math.isfinite(valeur)
        or valeur < 0
    ):
        raise RuntimeError(
            f"Réponse Proxmox invalide : valeur incorrecte pour {nom_champ}."
        )


def _lire_ressources_proxmox():
    try:
        transport = TransportProxmox(
            PROXMOX_URL, PROXMOX_TOKEN_ID, PROXMOX_TOKEN_SECRET, PROXMOX_CA_FILE
        )
        ressources = transport.lire_donnees("/api2/json/cluster/resources")
    except ErreurProxmox as erreur:
        message = str(erreur)
    else:
        if not isinstance(ressources, list):
            raise RuntimeError(
                "Réponse Proxmox invalide : la liste des ressources est absente ou invalide."
            )
        if any(not isinstance(ressource, dict) for ressource in ressources):
            raise RuntimeError(
                "Réponse Proxmox invalide : une ressource n'est pas un objet."
            )
        return transport, ressources
    raise RuntimeError(message)


def etat_proxmox() -> dict:
    """Retourne l'état des nœuds et des VM/conteneurs Proxmox en lecture seule."""
    _, ressources = _lire_ressources_proxmox()

    noeuds = []
    machines = []

    for ressource in ressources:
        type_ressource = ressource.get("type")

        for champ in ("cpu", "mem", "maxmem"):
            _nombre_proxmox_valide(
                ressource.get(champ), champ
            )

        if type_ressource in ("node", "qemu", "lxc") and any(
            ressource.get(champ) is not None and not isinstance(ressource[champ], str)
            for champ in ("node", "status")
        ):
            raise RuntimeError("Réponse Proxmox invalide : ressource incorrecte.")

        if type_ressource in ("qemu", "lxc") and (
            ressource.get("vmid") is not None
            and (type(ressource["vmid"]) is not int or ressource["vmid"] <= 0)
        ):
            raise RuntimeError("Réponse Proxmox invalide : ressource incorrecte.")

        etat = ressource.get("status", "inconnu")
        if etat is None:
            etat = "unknown"

        if type_ressource == "node":
            noeuds.append({
                "nom": ressource.get("node"),
                "etat": etat,
                "cpu_pourcent": (
                    round(ressource["cpu"] * 100, 1)
                    if ressource.get("cpu") is not None else None
                ),
                "memoire_utilisee_mo": (
                    round(ressource["mem"] / 1024**2)
                    if ressource.get("mem") is not None else None
                ),
                "memoire_totale_mo": (
                    round(ressource["maxmem"] / 1024**2)
                    if ressource.get("maxmem") is not None else None
                ),
            })

        elif type_ressource in ("qemu", "lxc"):
            machines.append({
                "type": "VM" if type_ressource == "qemu" else "conteneur",
                "id": ressource.get("vmid"),
                "identifiant": ressource.get("id"),
                "tags": ressource.get("tags"),
                "nom": ressource.get("name"),
                "noeud": ressource.get("node"),
                "etat": etat,
                "cpu_pourcent": (
                    round(ressource["cpu"] * 100, 1)
                    if ressource.get("cpu") is not None else None
                ),
                "memoire_utilisee_mo": (
                    round(ressource["mem"] / 1024**2)
                    if ressource.get("mem") is not None else None
                ),
                "memoire_totale_mo": (
                    round(ressource["maxmem"] / 1024**2)
                    if ressource.get("maxmem") is not None else None
                ),
            })

    machines_par_type = {}
    machines_par_etat = {}
    machines_par_type_et_etat = {}

    for machine in machines:
        type_machine = machine["type"]
        etat_machine = machine["etat"]

        machines_par_type[type_machine] = (
            machines_par_type.get(type_machine, 0) + 1
        )
        machines_par_etat[etat_machine] = (
            machines_par_etat.get(etat_machine, 0) + 1
        )

        if type_machine not in machines_par_type_et_etat:
            machines_par_type_et_etat[type_machine] = {}

        machines_par_type_et_etat[type_machine][etat_machine] = (
            machines_par_type_et_etat[type_machine].get(etat_machine, 0) + 1
        )

    for type_machine in machines_par_type:
        for etat in ("running", "stopped", "unknown"):
            machines_par_type_et_etat.setdefault(
                type_machine, {}
            ).setdefault(etat, 0)

    return {
        "disponible": True,
        "nombre_noeuds": len(noeuds),
        "noeuds": sorted(noeuds, key=lambda n: n["nom"] or ""),
        "nombre_machines": len(machines),
        "machines_par_type": dict(sorted(machines_par_type.items())),
        "machines_par_etat": dict(sorted(machines_par_etat.items())),
        "machines_par_type_et_etat": {
            type_machine: dict(sorted(etats.items()))
            for type_machine, etats in sorted(
                machines_par_type_et_etat.items()
            )
        },
        "machines": sorted(
            machines,
            key=lambda m: (m["noeud"] or "", m["id"] or 0),
        ),
    }


def inventaire_os_proxmox() -> dict:
    """Collecte les informations OS des VM QEMU en fonctionnement, en lecture seule."""
    transport, ressources = _lire_ressources_proxmox()

    machines = []

    for ressource in ressources:
        if (
            ressource.get("type") != "qemu"
            or ressource.get("status") != "running"
        ):
            continue

        vmid = ressource.get("vmid")
        noeud = ressource.get("node")
        machine = {
            "vmid": vmid,
            "nom": ressource.get("name"),
            "noeud": noeud,
            "etat_collecte": "indisponible",
            "nom_os": None,
            "version_os": None,
            "version_id_os": None,
            "noyau": None,
        }

        if (
            isinstance(vmid, bool)
            or not isinstance(vmid, int)
            or vmid <= 0
            or not isinstance(noeud, str)
            or noeud in ("", ".", "..")
            or any(
                not (caractere.isascii() and (
                    caractere.isalnum() or caractere in "_.-"
                ))
                for caractere in noeud
            )
        ):
            machine["etat_collecte"] = "identifiants_invalides"
            machines.append(machine)
            continue

        try:
            donnees_os = transport.lire_donnees(
                f"/api2/json/nodes/{noeud}/qemu/{vmid}/agent/get-osinfo"
            )
            os_info = (
                donnees_os.get("result", donnees_os)
                if isinstance(donnees_os, dict)
                else donnees_os
            )

            if not isinstance(os_info, dict):
                raise ErreurProxmox("structure_invalide")
            else:
                machine.update({
                    "nom_os": os_info.get("pretty-name") or os_info.get("name"),
                    "version_os": os_info.get("version-id") or os_info.get("version"),
                    "version_id_os": os_info.get("version-id"),
                    "noyau": os_info.get("kernel-release"),
                    "etat_collecte": (
                        "collecte_ok"
                        if os_info.get("name") or os_info.get("pretty-name")
                        else "os_inconnu"
                    ),
                })
        except ErreurProxmox as erreur:
            machine["diagnostic_collecte"] = {"code": erreur.code, "message": str(erreur)}
            if erreur.code in ("authentification", "permissions", "tls", "redirection"):
                machine["etat_collecte"] = "erreur_api"
            elif erreur.code in ("json_invalide", "structure_invalide"):
                machine["etat_collecte"] = "reponse_os_invalide"
            else:
                machine["etat_collecte"] = "agent_indisponible"

        machines.append(machine)

    return {
        "disponible": True,
        "nombre_vm_qemu_en_fonctionnement": len(machines),
        "nombre_os_identifies": sum(
            machine["etat_collecte"] == "collecte_ok"
            for machine in machines
        ),
        "machines": sorted(
            machines,
            key=lambda machine: (
                machine["noeud"] if isinstance(machine["noeud"], str) else "",
                machine["vmid"] if isinstance(machine["vmid"], int) else 0,
            ),
        ),
    }


def rechercher_cve(produit: str, version: str, limite: int = 20) -> dict:
    """Recherche des CVE candidates dans l'API publique NVD, sans confirmer leur applicabilité."""
    if not isinstance(produit, str) or not produit.strip():
        raise ValueError("Le produit doit être une chaîne non vide.")
    if not isinstance(version, str) or not version.strip():
        raise ValueError("La version doit être une chaîne non vide.")
    if isinstance(limite, bool) or not isinstance(limite, int) or not 1 <= limite <= 20:
        raise ValueError("La limite doit être un entier compris entre 1 et 20.")

    parametres = urlencode({
        "keywordSearch": f"{produit.strip()} {version.strip()}",
        "resultsPerPage": limite,
    })
    url = f"https://services.nvd.nist.gov/rest/json/cves/2.0?{parametres}"
    requete = urllib.request.Request(
        url,
        headers={"User-Agent": "LabPilot/0.1.0"},
    )

    try:
        with urllib.request.urlopen(requete, timeout=10) as reponse:
            donnees = json.loads(reponse.read().decode("utf-8"))
    except urllib.error.HTTPError as erreur:
        return {
            "disponible": False,
            "erreur": "erreur_http",
            "code_http": erreur.code,
            "cve": [],
        }
    except (urllib.error.URLError, TimeoutError, ConnectionError):
        return {
            "disponible": False,
            "erreur": "erreur_reseau",
            "cve": [],
        }
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {
            "disponible": False,
            "erreur": "reponse_json_invalide",
            "cve": [],
        }

    if not isinstance(donnees, dict):
        return {"disponible": False, "erreur": "reponse_json_invalide", "cve": []}

    vulnerabilites = donnees.get("vulnerabilities", [])
    if not isinstance(vulnerabilites, list):
        return {"disponible": False, "erreur": "reponse_json_invalide", "cve": []}

    cves = []
    for element in vulnerabilites[:limite]:
        if not isinstance(element, dict):
            return {"disponible": False, "erreur": "reponse_json_invalide", "cve": []}

        cve = element.get("cve")
        if not isinstance(cve, dict):
            return {"disponible": False, "erreur": "reponse_json_invalide", "cve": []}

        identifiant = cve.get("id")
        if not isinstance(identifiant, str):
            continue

        descriptions = cve.get("descriptions", [])
        if not isinstance(descriptions, list):
            return {"disponible": False, "erreur": "reponse_json_invalide", "cve": []}
        if any(not isinstance(item, dict) for item in descriptions):
            return {"disponible": False, "erreur": "reponse_json_invalide", "cve": []}

        description = next(
            (
                item.get("value")
                for item in descriptions
                if item.get("lang") == "en" and isinstance(item.get("value"), str)
            ),
            None,
        )

        scores = cve.get("metrics", {})
        if not isinstance(scores, dict):
            return {"disponible": False, "erreur": "reponse_json_invalide", "cve": []}

        cvss = None
        for cle in ("cvssMetricV40", "cvssMetricV31", "cvssMetricV30", "cvssMetricV2"):
            metriques = scores.get(cle, [])
            if not isinstance(metriques, list):
                return {"disponible": False, "erreur": "reponse_json_invalide", "cve": []}
            if metriques:
                premiere = metriques[0]
                if not isinstance(premiere, dict):
                    return {"disponible": False, "erreur": "reponse_json_invalide", "cve": []}
                cvss_data = premiere.get("cvssData", {})
                if not isinstance(cvss_data, dict):
                    return {"disponible": False, "erreur": "reponse_json_invalide", "cve": []}
                cvss = cvss_data.get("baseScore")
                break

        references = cve.get("references", [])
        if not isinstance(references, list):
            return {"disponible": False, "erreur": "reponse_json_invalide", "cve": []}
        if any(not isinstance(reference, dict) for reference in references):
            return {"disponible": False, "erreur": "reponse_json_invalide", "cve": []}

        configurations = cve.get("configurations", [])
        if (
            not isinstance(configurations, list)
            or any(not isinstance(configuration, dict) for configuration in configurations)
        ):
            return {
                "disponible": False,
                "erreur": "reponse_json_invalide",
                "cve": [],
            }

        cves.append({
            "id": identifiant,
            "configurations": configurations,
            "description": description,
            "score_cvss": cvss,
            "date_publication": cve.get("published"),
            "date_modification": cve.get("lastModified"),
            "references": [
                reference["url"]
                for reference in references
                if isinstance(reference.get("url"), str)
            ],
            "applicabilite": "a_verifier",
        })

    return {
        "disponible": True,
        "source": "NVD",
        "nombre_resultats": len(cves),
        "cve": cves,
        "avertissement": (
            "Résultats de recherche par mots-clés : ils ne confirment pas "
            "l'applicabilité d'une CVE au produit ou à sa version. "
            "Vérifier les configurations CPE et les avis de sécurité du fournisseur."
        ),
    }


def audit_cve_proxmox(limite_par_machine: int = 20) -> dict:
    """Recherche des CVE candidates pour les OS des VM QEMU en fonctionnement."""
    if (
        isinstance(limite_par_machine, bool)
        or not isinstance(limite_par_machine, int)
        or not 1 <= limite_par_machine <= 20
    ):
        return {
            "disponible": False,
            "erreur": "limite_par_machine_invalide",
            "machines": [],
        }

    try:
        inventaire = inventaire_os_proxmox()
    except Exception as erreur:
        return {
            "disponible": False,
            "erreur": "inventaire_proxmox_indisponible",
            "detail": str(erreur),
            "machines": [],
        }

    if (
        not isinstance(inventaire, dict)
        or not isinstance(inventaire.get("machines"), list)
        or any(not isinstance(machine, dict) for machine in inventaire["machines"])
    ):
        return {
            "disponible": False,
            "erreur": "inventaire_proxmox_invalide",
            "machines": [],
        }

    machines_auditees = []

    for machine in inventaire["machines"]:
        resultat_machine = dict(machine)
        resultat_machine["cve"] = []
        resultat_machine["resultat_cve_normalise"] = None
        resultat_machine["etat_audit_cve"] = "ignoree_os_non_identifie"

        nom_os = machine.get("nom_os")
        if (
            machine.get("etat_collecte") != "collecte_ok"
            or not isinstance(nom_os, str)
            or not nom_os.strip()
        ):
            machines_auditees.append(resultat_machine)
            continue

        noyau = machine.get("noyau")
        nom_machine = machine.get("nom")
        version = machine.get("version_id_os") or machine.get("version_os")

        systeme = identifier_systeme(
            nom_os=nom_os,
            version=version if isinstance(version, str) else None,
            noyau=noyau,
            nom_machine=nom_machine,
        )

        resultat_machine["famille_os"] = systeme.famille
        resultat_machine["produit_os"] = systeme.produit
        resultat_machine["version_os_detectee"] = systeme.version
        resultat_machine["connecteur_securite"] = systeme.connecteur

        if systeme.produit != "Système non identifié":
            resultat_machine["produit_cve"] = systeme.produit

        if systeme.produit == "Home Assistant OS":
            resultat_machine["version_produit_cve"] = systeme.version

        if systeme.produit == "TrueNAS":
            resultat_machine["etat_audit_cve"] = (
                "ignoree_version_produit_inconnue"
            )
            resultat_machine["motif_audit_cve"] = (
                "Version réelle de TrueNAS inconnue ; "
                "la version Debian sous-jacente n'est pas utilisée."
            )
            machines_auditees.append(resultat_machine)
            continue

        recherche_nvd_autorisee = systeme.produit in {
            "Debian",
            "Ubuntu",
        }

        if (
            systeme.produit == "Debian"
            and not connecteur_disponible(systeme)
        ):
            noeud = machine.get("noeud")
            vmid = machine.get("vmid")

            if (
                not isinstance(noeud, str)
                or not noeud.strip()
                or isinstance(vmid, bool)
                or not isinstance(vmid, int)
                or vmid <= 0
                or not isinstance(systeme.version, str)
                or not systeme.version.strip()
            ):
                resultat_connecteur = finaliser_resultat_connecteur_cve({
                    "produit": "Debian",
                    "version_detectee": (
                        systeme.version
                        if isinstance(systeme.version, str)
                        and systeme.version.strip()
                        else "inconnue"
                    ),
                    "source": "Debian Security Tracker",
                    "disponible": False,
                    "erreur": "contexte_machine_invalide",
                    "resultats": [],
                })
            else:
                resultat_connecteur = auditer_paquets_debian_proxmox(
                    noeud.strip(),
                    vmid,
                    systeme.version.strip(),
                )

            resultat_machine["resultat_cve_normalise"] = (
                resultat_connecteur
            )
            resultat_machine["source_cve"] = resultat_connecteur["source"]

            if resultat_connecteur["disponible"]:
                resultat_machine["cve"] = [
                    {
                        "id": avis["identifiant"],
                        "applicabilite": avis["statut"],
                    }
                    for avis in resultat_connecteur["resultats"][:limite_par_machine]
                ]
                resultat_machine["etat_audit_cve"] = (
                    "connecteur_securite_termine"
                )
            else:
                resultat_machine["etat_audit_cve"] = (
                    "erreur_connecteur_securite"
                )
                resultat_machine["erreur_cve"] = (
                    resultat_connecteur["erreur"]
                )

            machines_auditees.append(resultat_machine)
            continue

        if connecteur_disponible(systeme):
            resultat_connecteur = executer_connecteur_securite(systeme)
            resultat_machine["resultat_cve_normalise"] = (
                resultat_connecteur
            )
            resultat_machine["source_cve"] = resultat_connecteur["source"]

            if resultat_connecteur["disponible"]:
                resultat_machine["cve"] = [
                    {
                        "id": avis["identifiant"],
                        "applicabilite": avis["statut"],
                    }
                    for avis in resultat_connecteur["resultats"][:limite_par_machine]
                ]
                resultat_machine["etat_audit_cve"] = (
                    "connecteur_securite_termine"
                )
            else:
                resultat_machine["etat_audit_cve"] = (
                    "erreur_connecteur_securite"
                )
                resultat_machine["erreur_cve"] = (
                    resultat_connecteur["erreur"]
                )

            machines_auditees.append(resultat_machine)
            continue

        if (
            not connecteur_disponible(systeme)
            and not recherche_nvd_autorisee
        ):
            resultat_machine["etat_audit_cve"] = (
                "ignoree_source_produit_non_integree"
            )
            resultat_machine["motif_audit_cve"] = (
                f"Aucun connecteur de sécurité enregistré pour "
                f"{systeme.produit}, et aucune recherche NVD "
                "complémentaire n'est configurée pour ce produit."
            )
            machines_auditees.append(resultat_machine)
            continue

        if not isinstance(version, str) or not version.strip():
            resultat_machine["etat_audit_cve"] = "ignoree_version_inconnue"
            machines_auditees.append(resultat_machine)
            continue

        try:
            recherche = rechercher_cve(
                produit=nom_os.strip(),
                version=version.strip(),
                limite=limite_par_machine,
            )
        except Exception as erreur:
            resultat_machine["etat_audit_cve"] = "erreur_recherche_cve"
            resultat_machine["erreur_cve"] = type(erreur).__name__
            resultat_machine["resultat_cve_normalise"] = (
                finaliser_resultat_connecteur_cve({
                    "produit": nom_os.strip(),
                    "version_detectee": version.strip(),
                    "source": "NVD",
                    "disponible": False,
                    "erreur": "erreur_recherche_cve",
                    "resultats": [],
                })
            )
            machines_auditees.append(resultat_machine)
            continue

        if (
            not isinstance(recherche, dict)
            or recherche.get("disponible") is not True
            or not isinstance(recherche.get("cve"), list)
            or any(not isinstance(cve, dict) for cve in recherche["cve"])
        ):
            resultat_machine["etat_audit_cve"] = "erreur_recherche_cve"
            if isinstance(recherche, dict) and recherche.get("disponible") is not True:
                erreur_nvd = recherche.get("erreur")
                resultat_machine["erreur_cve"] = (
                    erreur_nvd.strip()
                    if isinstance(erreur_nvd, str) and erreur_nvd.strip()
                    else "reponse_indisponible"
                )
            else:
                resultat_machine["erreur_cve"] = "reponse_invalide"

            resultat_machine["resultat_cve_normalise"] = (
                finaliser_resultat_connecteur_cve({
                    "produit": nom_os.strip(),
                    "version_detectee": version.strip(),
                    "source": "NVD",
                    "disponible": False,
                    "erreur": resultat_machine["erreur_cve"],
                    "resultats": [],
                })
            )
        else:
            resultat_machine["cve"] = recherche["cve"]
            resultat_machine["source_cve"] = recherche.get("source", "NVD")
            resultat_machine["resultat_cve_normalise"] = (
                adapter_resultat_nvd_cve(
                    recherche,
                    produit=nom_os.strip(),
                    version=version.strip(),
                )
            )
            resultat_machine["avertissement_cve"] = recherche.get(
                "avertissement",
                "Les CVE candidates doivent être vérifiées avant toute conclusion.",
            )
            resultat_machine["etat_audit_cve"] = "recherche_nvd_terminee"

        machines_auditees.append(resultat_machine)

    return {
        "disponible": True,
        "nombre_machines": len(machines_auditees),
        "nombre_machines_auditees": sum(
            machine["etat_audit_cve"] == "terminee"
            for machine in machines_auditees
        ),
        "nombre_recherches_nvd_terminees": sum(
            machine["etat_audit_cve"] == "recherche_nvd_terminee"
            for machine in machines_auditees
        ),
        "nombre_connecteurs_securite_termines": sum(
            machine["etat_audit_cve"] == "connecteur_securite_termine"
            for machine in machines_auditees
        ),
        "machines": machines_auditees,
        "avertissement": (
            "Les résultats NVD sont des CVE candidates issues d'une recherche "
            "par mots-clés. Ils ne prouvent pas l'applicabilité à une machine. "
            "Vérifier les CPE, les versions affectées et les avis des fournisseurs."
        ),
    }


def etat_reseau_local() -> dict:
    from labpilot.reseau.reseau_local import etat_reseau_local as collecter

    return collecter()


def inventaire_reseau_noeud_proxmox(noeud: str) -> dict:
    # Le collecteur importe ce module pour la configuration Proxmox.
    from labpilot.reseau.reseau_proxmox import inventaire_reseau_noeud_proxmox as collecter

    return collecter(noeud)


def inventaire_reseau_invite_proxmox(vmid: int, observer: bool = False) -> dict:
    from labpilot.reseau.reseau_proxmox import inventaire_reseau_invite_proxmox as collecter

    return collecter(vmid, observer=observer)


def audit_mac_proxmox() -> dict:
    from labpilot.reseau.audit_mac_proxmox import audit_mac_proxmox as auditer

    return auditer()


OUTILS = {
    "heure_actuelle": heure_actuelle,
    "heure_dans": heure_dans,
    "etat_systeme": etat_systeme,
    "etat_gpu": etat_gpu,
    "etat_ollama": etat_ollama,
    "etat_home_assistant": etat_home_assistant,
    "etat_proxmox": etat_proxmox,
    "inventaire_os_proxmox": inventaire_os_proxmox,
    "rechercher_cve": rechercher_cve,
    "audit_cve_proxmox": audit_cve_proxmox,
    "etat_reseau_local": etat_reseau_local,
    "inventaire_reseau_noeud_proxmox": inventaire_reseau_noeud_proxmox,
    "inventaire_reseau_invite_proxmox": inventaire_reseau_invite_proxmox,
    "audit_mac_proxmox": audit_mac_proxmox,
}

DEFINITIONS_OUTILS = [
    {
        "type": "function",
        "function": {
            "name": "heure_actuelle",
            "description": "Retourne l heure actuelle.",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "heure_dans",
            "description": "Retourne l heure dans un nombre de minutes donné.",
            "parameters": {
                "type": "object",
                "properties": {
                    "minutes": {
                        "type": "integer",
                        "description": "Nombre de minutes à ajouter à l heure actuelle.",
                    },
                },
                "required": ["minutes"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "etat_systeme",
            "description": "Retourne l état actuel du système.",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "etat_gpu",
            "description": "Retourne l état des GPU NVIDIA visibles par le système.",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "etat_ollama",
            "description": "Retourne l état du serveur Ollama, les modèles disponibles et les modèles actuellement actifs.",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "etat_home_assistant",
            "description": (
                "Retourne la version de Home Assistant, le nombre d'entités "
                "et leur répartition par domaine. Cet outil est en lecture seule."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "etat_proxmox",
            "description": (
                "Consulte en lecture seule le cluster Proxmox. "
                "Les champs type, id, nom, noeud et etat proviennent "
                "des données de l'API. Le type vaut VM ou conteneur "
                "et ne doit jamais être déduit de l'état. Les états "
                "possibles comprennent running, stopped et unknown. "
                "Un état unknown n'est pas un état stopped. "
                "Si le nom vaut null, il est inconnu et ne doit pas "
                "être inventé. Pour les totaux, compte les entrées "
                "de machines et classe-les selon leur type et leur "
                "état. Ne déduis pas de machines supplémentaires "
                "à partir des tags ou des identifiants."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inventaire_os_proxmox",
            "description": (
                "Collecte en lecture seule les informations du système "
                "d'exploitation des VM QEMU en fonctionnement via leur "
                "agent invité Proxmox. Une collecte peut être indisponible "
                "si l'agent ne répond pas. Cet outil ne détecte pas les CVE "
                "et ne couvre pas les conteneurs LXC."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "rechercher_cve",
            "description": (
                "Recherche des CVE candidates dans la base publique NVD "
                "à partir d'un nom de produit et d'une version. "
                "Les résultats sont indicatifs : ils ne prouvent pas "
                "que le produit ou la version est vulnérable. "
                "Cet outil est en lecture seule."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "produit": {
                        "type": "string",
                        "description": "Nom du produit à rechercher, par exemple OpenSSH.",
                    },
                    "version": {
                        "type": "string",
                        "description": "Version exacte à rechercher, par exemple 9.8.",
                    },
                    "limite": {
                        "type": "integer",
                        "description": "Nombre maximal de résultats, entre 1 et 20. Par défaut : 20.",
                    },
                },
                "required": ["produit", "version"],
            },
        },
    },

    {
        "type": "function",
        "function": {
            "name": "audit_cve_proxmox",
            "description": (
                "Réalise un audit indicatif des CVE des VM QEMU Proxmox "
                "en fonctionnement. Collecte leur OS via l'agent invité, "
                "puis recherche des CVE candidates dans la NVD pour les OS "
                "et versions identifiés. Ignore les machines dont l'OS ou "
                "la version n'est pas identifié, et poursuit l'audit si une "
                "recherche échoue. Les résultats ne prouvent pas qu'une CVE "
                "est applicable : vérifier les CPE et les avis fournisseurs. "
                "Outil en lecture seule, limité aux VM QEMU, pas aux LXC."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "limite_par_machine": {
                        "type": "integer",
                        "description": (
                            "Nombre maximal de CVE candidates par VM, "
                            "entre 1 et 20. Par défaut : 20."
                        ),
                    },
                },
                "required": [],
            },
        },
    },

    {
        "type": "function",
        "function": {
            "name": "etat_reseau_local",
            "description": (
                "Consulte en lecture seule les interfaces, adresses et routes observées dans "
                "l’espace réseau du processus LabPilot. Une collecte partielle conserve les données exploitables "
                "et indique les limites rencontrées."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inventaire_reseau_noeud_proxmox",
            "description": (
                "Consulte le réseau d’un nœud Proxmox visible en lecture seule. Distingue "
                "la configuration et les relations déclarées de l’activité rapportée. Une "
                "collecte partielle conserve les sections exploitables et signale leurs limites."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "noeud": {
                        "type": "string",
                        "description": "Nom du nœud Proxmox visible.",
                    },
                },
                "required": ["noeud"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inventaire_reseau_invite_proxmox",
            "description": (
                "Consulte en lecture seule la configuration réseau déclarée d’une VM QEMU ou "
                "d’un conteneur LXC visible. L’observation des interfaces d’un invité actif "
                "est facultative et doit être demandée explicitement. Les données déclarées "
                "et observées restent distinctes. Une collecte partielle conserve les données exploitables."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "vmid": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 2**53 - 1,
                        "description": "Identifiant entier strictement positif de l’invité.",
                    },
                    "observer": {
                        "type": "boolean",
                        "default": False,
                        "description": "Demande explicitement l’observation des interfaces.",
                    },
                },
                "required": ["vmid"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "audit_mac_proxmox",
            "description": (
                "Recherche en lecture seule les MAC dupliquées dans les configurations déclarées "
                "des VM QEMU et conteneurs LXC visibles, y compris arrêtés. La collecte est "
                "bornée et une restitution partielle couvre uniquement les données exploitables. "
                "Un doublon déclaré ne prouve aucun conflit réseau réel ni un domaine L2 commun."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
                "additionalProperties": False,
            },
        },
    },

]
