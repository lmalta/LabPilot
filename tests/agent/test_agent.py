import json
import pytest
from unittest.mock import patch
from labpilot.agent.agent import Agent, MAX_CYCLES_OUTILS, executer_outil
from labpilot.agent.tools import etat_gpu, etat_ollama, etat_home_assistant
from labpilot.agent.tools import etat_proxmox, DEFINITIONS_OUTILS, audit_cve_proxmox, OUTILS
from labpilot.securite.security_connectors import (
    CONNECTEURS_SECURITE,
    connecteur_disponible,
    executer_connecteur_securite,
    identifier_systeme,
    ConnecteurSecurite,
)

def test_creation_agent():
    agent = Agent()

    assert agent.historique


def test_limite_boucle_appels_outils():
    agent = Agent()

    reponse_outil = {
        "role": "assistant",
        "tool_calls": [
            {
                "function": {
                    "name": "heure_actuelle",
                    "arguments": {},
                }
            }
        ],
    }

    with patch("labpilot.agent.agent.interroger_ollama", return_value=reponse_outil) as ollama:
        resultat = agent.executer("Teste la protection contre une boucle.")

    assert resultat == "Le nombre maximal d appels d outils a été atteint."
    assert ollama.call_count == MAX_CYCLES_OUTILS


def test_etat_gpu():
    sortie = (
        "0, NVIDIA GeForce RTX 3060, 12288, 5491, 6422, "
        "0, 34, 11.41\n"
    )

    with patch("labpilot.agent.tools.subprocess.run") as executer:
        executer.return_value.stdout = sortie

        resultat = etat_gpu()

    assert resultat == [
        {
            "index": 0,
            "nom": "NVIDIA GeForce RTX 3060",
            "memoire_totale_mo": 12288,
            "memoire_utilisee_mo": 5491,
            "memoire_disponible_mo": 6422,
            "utilisation_gpu_pourcent": 0,
            "temperature_c": 34,
            "consommation_w": 11.41,
        }
    ]

    executer.assert_called_once()


def test_etat_gpu_plusieurs_gpu():
    sortie = (
        "0, NVIDIA GeForce RTX 3060, 12288, 5491, 6422, 0, 34, 11.41\n"
        "1, NVIDIA GeForce RTX 4090, 24576, 1200, 23376, 12, 40, 80.50\n"
    )

    with patch("labpilot.agent.tools.subprocess.run") as executer:
        executer.return_value.stdout = sortie

        resultat = etat_gpu()

    assert resultat == [
        {
            "index": 0,
            "nom": "NVIDIA GeForce RTX 3060",
            "memoire_totale_mo": 12288,
            "memoire_utilisee_mo": 5491,
            "memoire_disponible_mo": 6422,
            "utilisation_gpu_pourcent": 0,
            "temperature_c": 34,
            "consommation_w": 11.41,
        },
        {
            "index": 1,
            "nom": "NVIDIA GeForce RTX 4090",
            "memoire_totale_mo": 24576,
            "memoire_utilisee_mo": 1200,
            "memoire_disponible_mo": 23376,
            "utilisation_gpu_pourcent": 12,
            "temperature_c": 40,
            "consommation_w": 80.50,
        },
    ]

    executer.assert_called_once()


def test_etat_gpu_erreur_nvidia_smi():
    with patch(
        "labpilot.agent.tools.subprocess.run",
        side_effect=FileNotFoundError("nvidia-smi introuvable"),
    ):
        resultat = executer_outil(
            {
                "function": {
                    "name": "etat_gpu",
                    "arguments": {},
                }
            }
        )

    assert resultat == {
        "erreur": "FileNotFoundError",
        "message": "nvidia-smi introuvable",
    }


def test_etat_ollama_erreur():
    with (
        patch("labpilot.ollama.ollama.OLLAMA_URL", "http://127.0.0.1:11434"),
        patch("labpilot.ollama.ollama.OLLAMA_ALLOWED_ENDPOINTS", "http://127.0.0.1:11434"),
        patch("labpilot.ollama.ollama_securite.socket.socket", side_effect=ConnectionError("détail fictif")),
    ):
        resultat = executer_outil(
            {
                "function": {
                    "name": "etat_ollama",
                    "arguments": {},
                }
            }
        )

    assert resultat == {
        "erreur": "ErreurOllama",
        "message": "La connexion à Ollama a échoué.",
    }


def test_etat_ollama():
    url = "http://127.0.0.1:11434"
    reponses = [
        {"version": "0.34.2"},
        {"models": [{"name": "qwen3-vl:8b"}, {"name": "qwen3:14b"}, {"name": "qwen3:8b"}]},
        {"models": [{"name": "qwen3:8b"}]},
    ]
    with (
        patch("labpilot.ollama.ollama.OLLAMA_URL", url),
        patch("labpilot.ollama.ollama.OLLAMA_ALLOWED_ENDPOINTS", url),
        patch("labpilot.agent.tools._echanger", side_effect=reponses) as echanger,
    ):
        resultat = etat_ollama()

    appels = echanger.call_args_list
    assert [appel.args[2] for appel in appels] == ["version", "tags", "ps"]
    assert all(appel.kwargs == {"delai": 5} for appel in appels)
    assert all(appel.args[0] is appels[0].args[0] for appel in appels)
    assert all(appel.args[1] is appels[0].args[1] for appel in appels)
    assert resultat == {
        "disponible": True,
        "version": "0.34.2",
        "modeles": ["qwen3-vl:8b", "qwen3:14b", "qwen3:8b"],
        "modeles_actifs": ["qwen3:8b"],
    }


JETON_HOME_ASSISTANT_FICTIF = "jeton-fictif-home-assistant"
DETAIL_HOME_ASSISTANT_FICTIF = "detail-interne-fictif-home-assistant"


@pytest.fixture
def http_home_assistant():
    with (
        patch("labpilot.agent.tools.HOME_ASSISTANT_URL", "https://home-assistant.example"),
        patch("labpilot.agent.tools.HOME_ASSISTANT_TOKEN", JETON_HOME_ASSISTANT_FICTIF),
        patch("labpilot.agent.tools.urllib.request.OpenerDirector.open") as ouvrir,
    ):
        yield ouvrir


def reponse_home_assistant(donnees):
    from io import BytesIO

    contenu = donnees if isinstance(donnees, bytes) else json.dumps(donnees).encode()
    return BytesIO(contenu)


def executer_etat_home_assistant():
    return executer_outil(
        {
            "function": {
                "name": "etat_home_assistant",
                "arguments": {},
            }
        }
    )


def verifier_erreur_home_assistant(resultat, motif):
    import re

    assert resultat.get("erreur") == "RuntimeError", resultat
    assert "disponible" not in resultat
    message = resultat["message"]
    assert JETON_HOME_ASSISTANT_FICTIF not in message
    assert DETAIL_HOME_ASSISTANT_FICTIF not in message
    assert re.search(motif, message, re.IGNORECASE), message


@pytest.mark.parametrize("protocole", ["http", "https"])
def test_etat_home_assistant(http_home_assistant, protocole):
    url = f"{protocole}://home-assistant.example"
    http_home_assistant.side_effect = [
        reponse_home_assistant({"version": "2026.9.2"}),
        reponse_home_assistant([
            {"entity_id": "sensor.temperature"},
            {"entity_id": "sensor.humidite"},
            {"entity_id": "light.salon"},
        ]),
    ]

    with patch("labpilot.agent.tools.HOME_ASSISTANT_URL", url + "/"):
        resultat = etat_home_assistant()

    assert resultat == {
        "disponible": True,
        "version": "2026.9.2",
        "nombre_entites": 3,
        "entites_par_domaine": {"light": 1, "sensor": 2},
    }
    requetes = [appel.args[0] for appel in http_home_assistant.call_args_list]
    assert [requete.full_url for requete in requetes] == [
        f"{url}/api/config",
        f"{url}/api/states",
    ]
    assert [requete.get_method() for requete in requetes] == ["GET", "GET"]
    assert [requete.get_header("Authorization") for requete in requetes] == [
        f"Bearer {JETON_HOME_ASSISTANT_FICTIF}",
        f"Bearer {JETON_HOME_ASSISTANT_FICTIF}",
    ]
    assert [appel.kwargs["timeout"] for appel in http_home_assistant.call_args_list] == [
        10, 10,
    ]


@pytest.mark.parametrize(
    "variable",
    ["HOME_ASSISTANT_URL", "HOME_ASSISTANT_TOKEN"],
    ids=["sans-url", "sans-jeton"],
)
def test_etat_home_assistant_configuration_absente(http_home_assistant, variable):
    with patch(f"labpilot.agent.tools.{variable}", None):
        resultat = executer_etat_home_assistant()

    verifier_erreur_home_assistant(resultat, r"configuration")
    http_home_assistant.assert_not_called()


@pytest.mark.parametrize(
    "url",
    [
        "home-assistant.example", "https://", "https://hote invalide",
        "ftp://home-assistant.example",
        "https://compte-fictif@home-assistant.example",
        "https://compte-fictif:mot-de-passe-fictif@home-assistant.example",
        "https://home-assistant.example?option=fictive",
        "https://home-assistant.example#fragment-fictif",
        "https://home-assistant.example:abc",
        "https://home-assistant.example:-1",
        "https://home-assistant.example:0",
        "https://home-assistant.example:65536",
    ],
    ids=[
        "sans-protocole", "sans-hote", "hote-invalide", "protocole-interdit",
        "utilisateur-integre", "mot-de-passe-integre", "parametres", "fragment",
        "port-non-numerique", "port-negatif", "port-zero", "port-hors-plage",
    ],
)
def test_etat_home_assistant_refuse_url_invalide(http_home_assistant, url):
    http_home_assistant.side_effect = [
        reponse_home_assistant({"version": "2026.9.2"}),
        reponse_home_assistant([]),
    ]

    with patch("labpilot.agent.tools.HOME_ASSISTANT_URL", url):
        resultat = executer_etat_home_assistant()

    http_home_assistant.assert_not_called()
    verifier_erreur_home_assistant(resultat, r"Home Assistant")


@pytest.mark.parametrize(
    "configuration",
    [{}, {"version": ""}, {"version": "   "}, {"version": 2026}, {"version": None}, []],
    ids=[
        "version-absente", "version-vide", "version-espaces",
        "version-numerique", "version-null", "configuration-non-objet",
    ],
)
def test_etat_home_assistant_refuse_configuration_invalide(
    http_home_assistant, configuration,
):
    http_home_assistant.side_effect = [
        reponse_home_assistant(configuration),
        reponse_home_assistant([]),
    ]

    verifier_erreur_home_assistant(
        executer_etat_home_assistant(), r"structure|version|réponse.*invalide",
    )
    http_home_assistant.assert_called_once()
    assert http_home_assistant.call_args.args[0].full_url.endswith("/api/config")


def test_etat_home_assistant_accepte_liste_vide(http_home_assistant):
    http_home_assistant.side_effect = [
        reponse_home_assistant({"version": "2026.9.2"}),
        reponse_home_assistant([]),
    ]

    assert etat_home_assistant() == {
        "disponible": True,
        "version": "2026.9.2",
        "nombre_entites": 0,
        "entites_par_domaine": {},
    }


@pytest.mark.parametrize(
    "entites",
    [
        {},
        None,
        [DETAIL_HOME_ASSISTANT_FICTIF],
        [{}],
        [{"entity_id": ""}],
        [{"entity_id": 42}],
        [{"entity_id": DETAIL_HOME_ASSISTANT_FICTIF}],
        [{"entity_id": ".temperature"}],
        [{"entity_id": "sensor."}],
        [{"entity_id": "   .temperature"}],
        [{"entity_id": "sensor.   "}],
    ],
    ids=[
        "objet-au-lieu-liste", "null-au-lieu-liste", "entite-non-objet",
        "id-absent", "id-vide", "id-numerique", "id-sans-point",
        "id-sans-domaine", "id-sans-identifiant", "domaine-espaces", "identifiant-espaces",
    ],
)
def test_etat_home_assistant_refuse_etats_invalides(http_home_assistant, entites):
    http_home_assistant.side_effect = [
        reponse_home_assistant({"version": "2026.9.2"}),
        reponse_home_assistant(entites),
    ]

    verifier_erreur_home_assistant(
        executer_etat_home_assistant(), r"structure|entit|réponse.*invalide",
    )


@pytest.mark.parametrize(
    ("type_erreur", "motif"),
    [
        ("connexion", r"connexion|ConnectionError"),
        ("reseau", r"connexion|réseau"),
        ("timeout", r"timeout|délai"),
        ("timeout-url", r"timeout|délai"),
        ("401", r"\b401\b|authentification"),
        ("403", r"\b403\b|permissions?|accès refusé"),
    ],
    ids=["connexion", "erreur-url", "timeout", "timeout-url", "http-401", "http-403"],
)
def test_etat_home_assistant_distingue_erreurs_http(
    http_home_assistant, type_erreur, motif,
):
    from urllib.error import HTTPError, URLError

    detail = f"{JETON_HOME_ASSISTANT_FICTIF} {DETAIL_HOME_ASSISTANT_FICTIF}"
    erreurs = {
        "connexion": ConnectionError(detail),
        "reseau": URLError(detail),
        "timeout": TimeoutError(detail),
        "timeout-url": URLError(TimeoutError(detail)),
        "401": HTTPError(
            "https://home-assistant.example/api/config", 401, detail, {}, None,
        ),
        "403": HTTPError(
            "https://home-assistant.example/api/config", 403, detail, {}, None,
        ),
    }
    http_home_assistant.side_effect = erreurs[type_erreur]

    verifier_erreur_home_assistant(executer_etat_home_assistant(), motif)
    http_home_assistant.assert_called_once()


def test_etat_home_assistant_refuse_json_invalide(http_home_assistant):
    http_home_assistant.return_value = reponse_home_assistant(
        f"{{{JETON_HOME_ASSISTANT_FICTIF} {DETAIL_HOME_ASSISTANT_FICTIF}".encode()
    )

    verifier_erreur_home_assistant(executer_etat_home_assistant(), r"json")
    http_home_assistant.assert_called_once()


@pytest.mark.parametrize("statut", [500, 503])
def test_etat_home_assistant_erreur_serveur_sans_fuite(http_home_assistant, statut):
    from urllib.error import HTTPError

    detail = f"{JETON_HOME_ASSISTANT_FICTIF} {DETAIL_HOME_ASSISTANT_FICTIF}"
    with reponse_home_assistant({"detail": detail}) as corps:
        http_home_assistant.side_effect = HTTPError(
            "https://home-assistant.example/api/config", statut, detail, {}, corps,
        )
        verifier_erreur_home_assistant(executer_etat_home_assistant(), r"http")

    http_home_assistant.assert_called_once()


@pytest.mark.parametrize("statut", [301, 302, 303, 307, 308])
@pytest.mark.parametrize(
    ("chemin", "destination"),
    [
        ("/api/config", "https://home-assistant.example/ailleurs"),
        ("/api/config", "https://autre-hote.example/ailleurs"),
        ("/api/states", "http://home-assistant.example/ailleurs"),
    ],
    ids=["meme-hote", "autre-hote", "https-vers-http"],
)
def test_etat_home_assistant_refuse_redirection(statut, chemin, destination):
    from email.message import Message
    from urllib.response import addinfourl

    base_url = "https://home-assistant.example"
    appels = []

    def transport_simule(_gestionnaire, _connexion, requete, **_options):
        appels.append((requete.full_url, requete.get_header("Authorization")))
        entetes = Message()
        if requete.full_url == f"{base_url}{chemin}":
            entetes["Location"] = destination
            code, corps = statut, b""
        else:
            code = 200
            urls_configuration = {f"{base_url}/api/config"}
            if chemin == "/api/config":
                urls_configuration.add(destination)
            corps = (
                {"version": "2026.9.2"} if requete.full_url in urls_configuration else []
            )
        reponse = addinfourl(
            reponse_home_assistant(corps), entetes, requete.full_url, code,
        )
        reponse.msg = "Réponse simulée"
        return reponse

    with (
        patch("labpilot.agent.tools.HOME_ASSISTANT_URL", base_url),
        patch("labpilot.agent.tools.HOME_ASSISTANT_TOKEN", JETON_HOME_ASSISTANT_FICTIF),
        patch("urllib.request._opener", None),
        patch("urllib.request.getproxies", return_value={}),
        patch(
            "urllib.request.AbstractHTTPHandler.do_open",
            autospec=True,
            side_effect=transport_simule,
        ),
    ):
        resultat = executer_etat_home_assistant()

    bearer = f"Bearer {JETON_HOME_ASSISTANT_FICTIF}"
    appels_attendus = [(f"{base_url}/api/config", bearer)]
    if chemin == "/api/states":
        appels_attendus.append((f"{base_url}/api/states", bearer))
    assert appels == appels_attendus
    verifier_erreur_home_assistant(resultat, r"http|redirection")


def test_etat_home_assistant_echec_second_appel(http_home_assistant):
    http_home_assistant.side_effect = [
        reponse_home_assistant({"version": "2026.9.2"}),
        TimeoutError(f"{JETON_HOME_ASSISTANT_FICTIF} {DETAIL_HOME_ASSISTANT_FICTIF}"),
    ]

    resultat = executer_etat_home_assistant()

    verifier_erreur_home_assistant(resultat, r"timeout|délai")
    assert "version" not in resultat
    assert "nombre_entites" not in resultat
    assert http_home_assistant.call_args_list[1].args[0].full_url.endswith("/api/states")
    assert http_home_assistant.call_count == 2


def test_etat_proxmox():
    ressources = [
        {
            "type": "node",
            "node": "maltas",
            "status": "online",
            "cpu": 0.25,
            "mem": 2 * 1024**3,
            "maxmem": 8 * 1024**3,
        },
        {
            "type": "node",
            "node": "Malta-D",
            "status": "offline",
        },
        {
            "type": "qemu",
            "id": "qemu/300",
            "vmid": 300,
            "name": "haos18-2",
            "node": "maltas",
            "status": "running",
            "tags": "test;linux",
            "cpu": 0.10,
            "mem": 1024**3,
            "maxmem": 2 * 1024**3,
        },
        {
            "type": "lxc",
            "id": "lxc/200",
            "vmid": 200,
            "name": "conteneur-test",
            "node": "Malta-D",
            "status": "stopped",
            "tags": None,
        },
    ]

    class Reponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self):
            return json.dumps({"data": ressources}).encode()

    with (
        patch("labpilot.agent.tools.PROXMOX_URL", "https://proxmox-test:8006"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_ID", "test@pve!readonly"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_SECRET", "secret-fictif"),
        patch("labpilot.proxmox.proxmox_http.os.path.isfile", return_value=True),
        patch(
            "labpilot.proxmox.proxmox_http.ssl.create_default_context"
        ) as create_context,
        patch(
            "labpilot.proxmox.proxmox_http.urllib.request.OpenerDirector.open",
            return_value=Reponse(),
        ) as urlopen,
    ):
        resultat = etat_proxmox()

    create_context.assert_called_once_with(
        cafile=etat_proxmox.__globals__["PROXMOX_CA_FILE"]
    )

    requete = urlopen.call_args.args[0]
    assert requete.full_url == (
        "https://proxmox-test:8006/api2/json/cluster/resources"
    )
    assert requete.get_header("Authorization") == (
        "PVEAPIToken=test@pve!readonly=secret-fictif"
    )
    assert requete.get_header("Accept") == "application/json"
    assert urlopen.call_args.kwargs["timeout"] == 10

    assert resultat["disponible"] is True
    assert resultat["nombre_noeuds"] == 2
    assert resultat["nombre_machines"] == 2
    assert resultat["machines_par_type"] == {
        "VM": 1,
        "conteneur": 1,
    }
    assert resultat["machines_par_etat"] == {
        "running": 1,
        "stopped": 1,
    }
    assert resultat["machines_par_type_et_etat"] == {
        "VM": {
            "running": 1,
            "stopped": 0,
            "unknown": 0,
        },
        "conteneur": {
            "running": 0,
            "stopped": 1,
            "unknown": 0,
        },
    }

    maltas = next(n for n in resultat["noeuds"] if n["nom"] == "maltas")
    assert maltas["etat"] == "online"
    assert maltas["cpu_pourcent"] == 25.0
    assert maltas["memoire_utilisee_mo"] == 2048
    assert maltas["memoire_totale_mo"] == 8192

    malta_d = next(n for n in resultat["noeuds"] if n["nom"] == "Malta-D")
    assert malta_d["etat"] == "offline"
    assert malta_d["cpu_pourcent"] is None

    vm = next(m for m in resultat["machines"] if m["id"] == 300)
    assert vm["type"] == "VM"
    assert vm["nom"] == "haos18-2"
    assert vm["memoire_utilisee_mo"] == 1024
    assert vm["identifiant"] == "qemu/300"
    assert vm["tags"] == "test;linux"

    conteneur = next(m for m in resultat["machines"] if m["id"] == 200)
    assert conteneur["type"] == "conteneur"
    assert conteneur["etat"] == "stopped"
    assert conteneur["identifiant"] == "lxc/200"
    assert conteneur["tags"] is None

    urlopen.assert_called_once()


def test_etat_proxmox_compte_separement_etats_nuls_et_arretes():
    from io import BytesIO

    from labpilot.agent.tools import etat_proxmox

    ressources = [
        {"type": "qemu", "node": "pve-exemple", "vmid": 103, "status": None},
        {"type": "qemu", "node": "pve-exemple", "vmid": 102, "status": "stopped"},
        {"type": "qemu", "node": "pve-exemple", "vmid": 101, "status": "unknown"},
    ]
    corps = BytesIO(json.dumps({"data": ressources}).encode())

    with (
        patch("labpilot.agent.tools.PROXMOX_URL", "https://pve.example"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_ID", "exemple@pve!readonly"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_SECRET", "secret-fictif"),
        patch("labpilot.proxmox.proxmox_http.os.path.isfile", return_value=True),
        patch("labpilot.proxmox.proxmox_http.ssl.create_default_context"),
        patch("labpilot.proxmox.proxmox_http.urllib.request.OpenerDirector.open", return_value=corps),
    ):
        resultat = etat_proxmox()

    assert resultat["nombre_machines"] == 3
    assert resultat["machines_par_etat"] == {"stopped": 1, "unknown": 2}
    assert resultat["machines_par_type_et_etat"] == {
        "VM": {"running": 0, "stopped": 1, "unknown": 2}
    }
    assert [(vm["id"], vm["etat"]) for vm in resultat["machines"]] == [
        (101, "unknown"), (102, "stopped"), (103, "unknown")
    ]


def test_etat_proxmox_configuration_absente():
    with (
        patch("labpilot.agent.tools.PROXMOX_URL", None),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_ID", None),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_SECRET", None),
        patch("labpilot.proxmox.proxmox_http.urllib.request.OpenerDirector.open") as urlopen,
    ):
        resultat = executer_outil({
            "function": {
                "name": "etat_proxmox",
                "arguments": {},
            }
        })

    assert resultat["erreur"] == "RuntimeError"
    urlopen.assert_not_called()


def test_etat_proxmox_erreur_api():
    with (
        patch("labpilot.agent.tools.PROXMOX_URL", "https://proxmox-test:8006"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_ID", "test@pve!readonly"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_SECRET", "secret-fictif"),
        patch("labpilot.proxmox.proxmox_http.os.path.isfile", return_value=True),
        patch("labpilot.proxmox.proxmox_http.ssl.create_default_context"),
        patch(
            "labpilot.proxmox.proxmox_http.urllib.request.OpenerDirector.open",
            side_effect=ConnectionError("secret-fictif"),
        ),
    ):
        resultat = executer_outil({
            "function": {
                "name": "etat_proxmox",
                "arguments": {},
            }
        })

    assert resultat["erreur"] == "RuntimeError"
    assert "secret-fictif" not in resultat["message"]


def test_etat_proxmox_authentification_refusee():
    from urllib.error import HTTPError

    with (
        patch("labpilot.agent.tools.PROXMOX_URL", "https://proxmox-test:8006"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_ID", "test@pve!readonly"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_SECRET", "secret-fictif"),
        patch("labpilot.proxmox.proxmox_http.os.path.isfile", return_value=True),
        patch("labpilot.proxmox.proxmox_http.ssl.create_default_context"),
        patch(
            "labpilot.proxmox.proxmox_http.urllib.request.OpenerDirector.open",
            side_effect=HTTPError(
                "https://proxmox-test:8006/api2/json/cluster/resources",
                401,
                "Unauthorized secret-fictif",
                {},
                None,
            ),
        ),
    ):
        resultat = executer_outil({
            "function": {
                "name": "etat_proxmox",
                "arguments": {},
            }
        })

    assert resultat["erreur"] == "RuntimeError"
    assert "secret-fictif" not in resultat["message"]
    assert "HTTP 401" in resultat["message"]


def test_etat_proxmox_permissions_insuffisantes():
    from urllib.error import HTTPError

    with (
        patch("labpilot.agent.tools.PROXMOX_URL", "https://proxmox-test:8006"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_ID", "test@pve!readonly"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_SECRET", "secret-fictif"),
        patch("labpilot.proxmox.proxmox_http.os.path.isfile", return_value=True),
        patch("labpilot.proxmox.proxmox_http.ssl.create_default_context"),
        patch(
            "labpilot.proxmox.proxmox_http.urllib.request.OpenerDirector.open",
            side_effect=HTTPError(
                "https://proxmox-test:8006/api2/json/cluster/resources",
                403,
                "Forbidden secret-fictif",
                {},
                None,
            ),
        ),
    ):
        resultat = executer_outil({
            "function": {
                "name": "etat_proxmox",
                "arguments": {},
            }
        })

    assert resultat["erreur"] == "RuntimeError"
    assert "secret-fictif" not in resultat["message"]
    assert "HTTP 403" in resultat["message"]


def test_etat_proxmox_certificat_ca_absent():
    with (
        patch("labpilot.agent.tools.PROXMOX_URL", "https://proxmox-test:8006"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_ID", "test@pve!readonly"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_SECRET", "secret-fictif"),
        patch("labpilot.proxmox.proxmox_http.os.path.isfile", return_value=False),
        patch("labpilot.proxmox.proxmox_http.ssl.create_default_context") as create_context,
        patch("labpilot.proxmox.proxmox_http.urllib.request.OpenerDirector.open") as urlopen,
    ):
        resultat = executer_outil({
            "function": {
                "name": "etat_proxmox",
                "arguments": {},
            }
        })

    assert resultat["erreur"] == "RuntimeError"
    assert "certificat CA Proxmox est introuvable" in resultat["message"]
    create_context.assert_not_called()
    urlopen.assert_not_called()


def test_etat_proxmox_reponse_data_non_liste():
    with (
        patch("labpilot.agent.tools.PROXMOX_URL", "https://proxmox-test:8006"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_ID", "test@pve!readonly"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_SECRET", "secret-fictif"),
        patch("labpilot.proxmox.proxmox_http.os.path.isfile", return_value=True),
        patch("labpilot.proxmox.proxmox_http.ssl.create_default_context"),
        patch("labpilot.proxmox.proxmox_http.urllib.request.OpenerDirector.open"),
        patch("labpilot.agent.tools.json.load", return_value={"data": "invalide"}),
    ):
        resultat = executer_outil({
            "function": {
                "name": "etat_proxmox",
                "arguments": {},
            }
        })

    assert resultat["erreur"] == "RuntimeError"


def test_etat_proxmox_ressource_invalide():
    with (
        patch("labpilot.agent.tools.PROXMOX_URL", "https://proxmox-test:8006"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_ID", "test@pve!readonly"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_SECRET", "secret-fictif"),
        patch("labpilot.proxmox.proxmox_http.os.path.isfile", return_value=True),
        patch("labpilot.proxmox.proxmox_http.ssl.create_default_context"),
        patch("labpilot.proxmox.proxmox_http.urllib.request.OpenerDirector.open"),
        patch("labpilot.agent.tools.json.load", return_value={"data": ["invalide"]}),
    ):
        resultat = executer_outil({
            "function": {
                "name": "etat_proxmox",
                "arguments": {},
            }
        })

    assert resultat["erreur"] == "RuntimeError"


def test_etat_proxmox_cpu_invalide():
    from unittest.mock import mock_open

    donnees_invalides = {
        "data": [
            {
                "type": "node",
                "node": "pve1",
                "status": "online",
                "cpu": "inconnu",
                "mem": 1024,
                "maxmem": 2048,
            }
        ]
    }

    with (
        patch("labpilot.agent.tools.PROXMOX_URL", "https://proxmox-test:8006"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_ID", "test@pve!readonly"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_SECRET", "secret-fictif"),
        patch("labpilot.proxmox.proxmox_http.os.path.isfile", return_value=True),
        patch("labpilot.proxmox.proxmox_http.ssl.create_default_context"),
        patch("labpilot.proxmox.proxmox_http.urllib.request.OpenerDirector.open"),
        patch("labpilot.agent.tools.json.load", return_value=donnees_invalides),
    ):
        resultat = executer_outil({
            "function": {
                "name": "etat_proxmox",
                "arguments": {},
            }
        })

    assert resultat["erreur"] == "RuntimeError"
    assert "inconnu" not in resultat["message"]


def test_etat_proxmox_memoire_invalide():
    for champ in ("mem", "maxmem"):
        donnees_invalides = {
            "data": [
                {
                    "type": "node",
                    "node": "pve1",
                    "status": "online",
                    "cpu": 0.25,
                    "mem": 1024,
                    "maxmem": 2048,
                    champ: "invalide",
                }
            ]
        }

        with (
            patch("labpilot.agent.tools.PROXMOX_URL", "https://proxmox-test:8006"),
            patch("labpilot.agent.tools.PROXMOX_TOKEN_ID", "test@pve!readonly"),
            patch("labpilot.agent.tools.PROXMOX_TOKEN_SECRET", "secret-fictif"),
            patch("labpilot.proxmox.proxmox_http.os.path.isfile", return_value=True),
            patch("labpilot.proxmox.proxmox_http.ssl.create_default_context"),
            patch("labpilot.proxmox.proxmox_http.urllib.request.OpenerDirector.open"),
            patch("labpilot.agent.tools.json.load", return_value=donnees_invalides),
        ):
            resultat = executer_outil({
                "function": {
                    "name": "etat_proxmox",
                    "arguments": {},
                }
            })

        assert resultat["erreur"] == "RuntimeError"
        assert champ in resultat["message"]


def test_etat_proxmox_cpu_nan():
    donnees_invalides = {
        "data": [
            {
                "type": "node",
                "node": "pve1",
                "status": "online",
                "cpu": float("nan"),
                "mem": 1024,
                "maxmem": 2048,
            }
        ]
    }

    with (
        patch("labpilot.agent.tools.PROXMOX_URL", "https://proxmox-test:8006"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_ID", "test@pve!readonly"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_SECRET", "secret-fictif"),
        patch("labpilot.proxmox.proxmox_http.os.path.isfile", return_value=True),
        patch("labpilot.proxmox.proxmox_http.ssl.create_default_context"),
        patch("labpilot.proxmox.proxmox_http.urllib.request.OpenerDirector.open"),
        patch("labpilot.agent.tools.json.load", return_value=donnees_invalides),
    ):
        resultat = executer_outil({
            "function": {
                "name": "etat_proxmox",
                "arguments": {},
            }
        })

    assert resultat["erreur"] == "RuntimeError"
    assert "cpu" in resultat["message"]


def test_inventaire_os_proxmox_recupere_os_vm():
    from labpilot.agent.tools import inventaire_os_proxmox

    ressources = {
        "data": [
            {
                "type": "qemu",
                "vmid": 300,
                "name": "haos18-2",
                "node": "pve1",
                "status": "running",
            },
            {
                "type": "qemu",
                "vmid": 301,
                "name": "vm-arretee",
                "node": "pve1",
                "status": "stopped",
            },
            {
                "type": "lxc",
                "vmid": 200,
                "name": "conteneur-test",
                "node": "pve1",
                "status": "running",
            },
        ]
    }
    informations_os = {
        "data": {
            "result": {
                "id": "debian",
                "name": "Debian GNU/Linux",
                "pretty-name": "Debian GNU/Linux 13 (trixie)",
                "version": "13 (trixie)",
                "version-id": "13",
                "kernel-release": "6.12.63+deb13-amd64",
            }
        }
    }

    reponse_ressources = type(
        "Reponse",
        (),
        {"__enter__": lambda self: self, "__exit__": lambda *args: None},
    )()
    reponse_os = type(
        "Reponse",
        (),
        {"__enter__": lambda self: self, "__exit__": lambda *args: None},
    )()

    with (
        patch("labpilot.agent.tools.PROXMOX_URL", "https://proxmox-test:8006"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_ID", "test@pve!readonly"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_SECRET", "secret-fictif"),
        patch("labpilot.proxmox.proxmox_http.os.path.isfile", return_value=True),
        patch("labpilot.proxmox.proxmox_http.ssl.create_default_context"),
        patch(
            "labpilot.proxmox.proxmox_http.urllib.request.OpenerDirector.open",
            side_effect=[reponse_ressources, reponse_os],
        ) as urlopen,
        patch(
            "labpilot.agent.tools.json.load",
            side_effect=[ressources, informations_os],
        ),
    ):
        resultat = inventaire_os_proxmox()

    assert resultat["machines"][0]["vmid"] == 300
    assert resultat["machines"][0]["nom_os"] == "Debian GNU/Linux 13 (trixie)"
    assert resultat["machines"][0]["version_os"] == "13"
    assert len(resultat["machines"]) == 1
    assert urlopen.call_count == 2


def test_inventaire_os_proxmox_continue_si_agent_indisponible():
    from urllib.error import URLError
    from labpilot.agent.tools import inventaire_os_proxmox

    ressources = {
        "data": [
            {
                "type": "qemu",
                "vmid": 300,
                "name": "haos18-2",
                "node": "pve1",
                "status": "running",
            },
            {
                "type": "qemu",
                "vmid": 302,
                "name": "vm-linux",
                "node": "pve1",
                "status": "running",
            },
        ]
    }
    informations_os = {
        "data": {
            "name": "Ubuntu",
            "pretty-name": "Ubuntu 24.04 LTS",
            "version-id": "24.04",
            "kernel-release": "6.8.0",
        }
    }

    reponse = type(
        "Reponse",
        (),
        {"__enter__": lambda self: self, "__exit__": lambda *args: None},
    )()

    with (
        patch("labpilot.agent.tools.PROXMOX_URL", "https://proxmox-test:8006"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_ID", "test@pve!readonly"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_SECRET", "secret-fictif"),
        patch("labpilot.proxmox.proxmox_http.os.path.isfile", return_value=True),
        patch("labpilot.proxmox.proxmox_http.ssl.create_default_context"),
        patch(
            "labpilot.proxmox.proxmox_http.urllib.request.OpenerDirector.open",
            side_effect=[reponse, URLError("agent indisponible"), reponse],
        ),
        patch(
            "labpilot.agent.tools.json.load",
            side_effect=[ressources, informations_os],
        ),
    ):
        resultat = inventaire_os_proxmox()

    machines = {machine["vmid"]: machine for machine in resultat["machines"]}

    assert machines[300]["etat_collecte"] == "agent_indisponible"
    assert machines[300]["nom_os"] is None
    assert machines[302]["etat_collecte"] == "collecte_ok"
    assert machines[302]["nom_os"] == "Ubuntu 24.04 LTS"
    assert resultat["nombre_os_identifies"] == 1


def test_inventaire_os_proxmox_authentification_refusee():
    from urllib.error import HTTPError
    from labpilot.agent.tools import inventaire_os_proxmox

    ressources = {
        "data": [
            {
                "type": "qemu",
                "vmid": 300,
                "name": "vm-test",
                "node": "pve1",
                "status": "running",
            }
        ]
    }

    reponse = type(
        "Reponse",
        (),
        {"__enter__": lambda self: self, "__exit__": lambda *args: None},
    )()

    with (
        patch("labpilot.agent.tools.PROXMOX_URL", "https://proxmox-test:8006"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_ID", "test@pve!readonly"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_SECRET", "secret-fictif"),
        patch("labpilot.proxmox.proxmox_http.os.path.isfile", return_value=True),
        patch("labpilot.proxmox.proxmox_http.ssl.create_default_context"),
        patch(
            "labpilot.proxmox.proxmox_http.urllib.request.OpenerDirector.open",
            side_effect=[
                reponse,
                HTTPError(
                    "https://proxmox-test:8006/api2/json/nodes/pve1/qemu/300/agent/get-osinfo",
                    401,
                    "Unauthorized secret-fictif",
                    {},
                    None,
                ),
            ],
        ),
        patch(
            "labpilot.agent.tools.json.load",
            return_value=ressources,
        ),
    ):
        resultat = inventaire_os_proxmox()

    assert resultat["machines"][0]["etat_collecte"] == "erreur_api"
    assert resultat["machines"][0]["diagnostic_collecte"]["code"] == "authentification"


def test_inventaire_os_proxmox_permissions_insuffisantes():
    from urllib.error import HTTPError
    from labpilot.agent.tools import inventaire_os_proxmox

    ressources = {
        "data": [
            {
                "type": "qemu",
                "vmid": 300,
                "name": "vm-test",
                "node": "pve1",
                "status": "running",
            }
        ]
    }

    reponse = type(
        "Reponse",
        (),
        {"__enter__": lambda self: self, "__exit__": lambda *args: None},
    )()

    with (
        patch("labpilot.agent.tools.PROXMOX_URL", "https://proxmox-test:8006"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_ID", "test@pve!readonly"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_SECRET", "secret-fictif"),
        patch("labpilot.proxmox.proxmox_http.os.path.isfile", return_value=True),
        patch("labpilot.proxmox.proxmox_http.ssl.create_default_context"),
        patch(
            "labpilot.proxmox.proxmox_http.urllib.request.OpenerDirector.open",
            side_effect=[
                reponse,
                HTTPError(
                    "https://proxmox-test:8006/api2/json/nodes/pve1/qemu/300/agent/get-osinfo",
                    403,
                    "Forbidden",
                    {},
                    None,
                ),
            ],
        ),
        patch(
            "labpilot.agent.tools.json.load",
            return_value=ressources,
        ),
    ):
        resultat = inventaire_os_proxmox()

    machine = resultat["machines"][0]
    assert machine["etat_collecte"] == "erreur_api"
    assert machine["nom_os"] is None
    assert resultat["nombre_os_identifies"] == 0
    assert resultat["machines"][0]["diagnostic_collecte"]["code"] == "permissions"


def test_inventaire_os_proxmox_reponse_os_invalide():
    from labpilot.agent.tools import inventaire_os_proxmox

    ressources = {
        "data": [
            {
                "type": "qemu",
                "vmid": 300,
                "name": "vm-test",
                "node": "pve1",
                "status": "running",
            }
        ]
    }

    reponse = type(
        "Reponse",
        (),
        {"__enter__": lambda self: self, "__exit__": lambda *args: None},
    )()

    with (
        patch("labpilot.agent.tools.PROXMOX_URL", "https://proxmox-test:8006"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_ID", "test@pve!readonly"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_SECRET", "secret-fictif"),
        patch("labpilot.proxmox.proxmox_http.os.path.isfile", return_value=True),
        patch("labpilot.proxmox.proxmox_http.ssl.create_default_context"),
        patch(
            "labpilot.proxmox.proxmox_http.urllib.request.OpenerDirector.open",
            side_effect=[reponse, reponse],
        ),
        patch(
            "labpilot.agent.tools.json.load",
            side_effect=[ressources, ValueError("JSON invalide")],
        ),
    ):
        resultat = inventaire_os_proxmox()

    machine = resultat["machines"][0]
    assert machine["etat_collecte"] == "reponse_os_invalide"
    assert machine["nom_os"] is None
    assert resultat["nombre_os_identifies"] == 0


def test_inventaire_os_proxmox_os_inconnu():
    from labpilot.agent.tools import inventaire_os_proxmox

    ressources = {
        "data": [
            {
                "type": "qemu",
                "vmid": 300,
                "name": "vm-test",
                "node": "pve1",
                "status": "running",
            }
        ]
    }

    reponse = type(
        "Reponse",
        (),
        {"__enter__": lambda self: self, "__exit__": lambda *args: None},
    )()

    with (
        patch("labpilot.agent.tools.PROXMOX_URL", "https://proxmox-test:8006"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_ID", "test@pve!readonly"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_SECRET", "secret-fictif"),
        patch("labpilot.proxmox.proxmox_http.os.path.isfile", return_value=True),
        patch("labpilot.proxmox.proxmox_http.ssl.create_default_context"),
        patch(
            "labpilot.proxmox.proxmox_http.urllib.request.OpenerDirector.open",
            side_effect=[reponse, reponse],
        ),
        patch(
            "labpilot.agent.tools.json.load",
            side_effect=[ressources, {"data": {}}],
        ),
    ):
        resultat = inventaire_os_proxmox()

    machine = resultat["machines"][0]
    assert machine["etat_collecte"] == "os_inconnu"
    assert machine["nom_os"] is None
    assert machine["version_os"] is None
    assert resultat["nombre_os_identifies"] == 0


def test_inventaire_os_proxmox_erreur_connexion():
    from labpilot.agent.tools import inventaire_os_proxmox

    with (
        patch("labpilot.agent.tools.PROXMOX_URL", "https://proxmox-test:8006"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_ID", "test@pve!readonly"),
        patch("labpilot.agent.tools.PROXMOX_TOKEN_SECRET", "secret-fictif"),
        patch("labpilot.proxmox.proxmox_http.os.path.isfile", return_value=True),
        patch("labpilot.proxmox.proxmox_http.ssl.create_default_context"),
        patch(
            "labpilot.proxmox.proxmox_http.urllib.request.OpenerDirector.open",
            side_effect=ConnectionError("secret-fictif"),
        ),
    ):
        with pytest.raises(RuntimeError) as erreur:
            inventaire_os_proxmox()

    assert "secret-fictif" not in str(erreur.value)
    assert "Connexion à Proxmox impossible" in str(erreur.value)
    assert erreur.value.__context__ is None
    assert erreur.value.__cause__ is None


def test_rechercher_cve_reponse_nvd_valide():
    from labpilot.agent.tools import rechercher_cve

    donnees = {
        "vulnerabilities": [
            {
                "cve": {
                    "id": "CVE-2025-12345",
                    "configurations": [
                        {
                            "nodes": [
                                {
                                    "operator": "OR",
                                    "negate": False,
                                    "cpeMatch": [
                                        {
                                            "vulnerable": True,
                                            "criteria": "cpe:2.3:a:openbsd:openssh:9.8:*:*:*:*:*:*:*",
                                            "matchCriteriaId": "test-123",
                                        }
                                    ],
                                }
                            ]
                        }
                    ],
                    "descriptions": [
                        {"lang": "en", "value": "Example vulnerability"}
                    ],
                    "metrics": {
                        "cvssMetricV31": [
                            {"cvssData": {"baseScore": 8.1}}
                        ]
                    },
                    "published": "2025-01-01T00:00:00.000",
                    "lastModified": "2025-01-02T00:00:00.000",
                    "references": [{"url": "https://example.com/advisory"}],
                }
            }
        ]
    }

    with patch("labpilot.agent.tools.urllib.request.urlopen") as urlopen:
        reponse = urlopen.return_value.__enter__.return_value
        reponse.read.return_value = json.dumps(donnees).encode("utf-8")

        resultat = rechercher_cve("OpenSSH", "9.8")

    assert resultat["disponible"] is True
    assert resultat["source"] == "NVD"
    assert resultat["nombre_resultats"] == 1
    assert resultat["cve"][0]["id"] == "CVE-2025-12345"
    assert len(resultat["cve"][0]["configurations"]) == 1
    assert resultat["cve"][0]["score_cvss"] == 8.1
    assert resultat["cve"][0]["applicabilite"] == "a_verifier"
    urlopen.assert_called_once()
    assert urlopen.call_args.kwargs["timeout"] == 10


@pytest.mark.parametrize(
    ("produit", "version", "limite"),
    [
        ("", "9.8", 20),
        ("OpenSSH", "", 20),
        ("OpenSSH", "9.8", 0),
        ("OpenSSH", "9.8", 21),
        ("OpenSSH", "9.8", True),
    ],
)

def test_rechercher_cve_rejette_parametres_invalides(
    produit, version, limite
):
    from labpilot.agent.tools import rechercher_cve

    with patch("labpilot.agent.tools.urllib.request.urlopen") as urlopen:
        with pytest.raises(ValueError):
            rechercher_cve(produit, version, limite)

    urlopen.assert_not_called()


def test_rechercher_cve_erreur_reseau():
    from urllib.error import URLError
    from labpilot.agent.tools import rechercher_cve

    with patch(
        "labpilot.agent.tools.urllib.request.urlopen",
        side_effect=URLError("erreur réseau fictive"),
    ):
        resultat = rechercher_cve("OpenSSH", "9.8")

    assert resultat == {
        "disponible": False,
        "erreur": "erreur_reseau",
        "cve": [],
    }

@pytest.mark.parametrize(
    "donnees",
    [
        [],
        {"vulnerabilities": [None]},
        {"vulnerabilities": [{"cve": None}]},
        {"vulnerabilities": [{"cve": {"id": "CVE-2025-12345", "descriptions": [None]}}]},
        {"vulnerabilities": [{"cve": {"id": "CVE-2025-12345", "metrics": None}}]},
        {"vulnerabilities": [{"cve": {"id": "CVE-2025-12345", "references": [None]}}]},
    ],
)
def test_rechercher_cve_reponse_nvd_malformee(donnees):
    from labpilot.agent.tools import rechercher_cve

    with patch("labpilot.agent.tools.urllib.request.urlopen") as urlopen:
        reponse = urlopen.return_value.__enter__.return_value
        reponse.read.return_value = json.dumps(donnees).encode("utf-8")

        resultat = rechercher_cve("OpenSSH", "9.8")

    assert resultat["disponible"] is False
    assert resultat["erreur"] == "reponse_json_invalide"
    assert resultat["cve"] == []


def test_audit_cve_proxmox_rejette_inventaire_mal_forme(monkeypatch):
    monkeypatch.setattr(
        "labpilot.agent.tools.inventaire_os_proxmox",
        lambda: {"disponible": True, "machines": [None]},
    )

    resultat = audit_cve_proxmox()

    assert resultat["disponible"] is False
    assert resultat["erreur"] == "inventaire_proxmox_invalide"
    assert resultat["machines"] == []


def test_audit_cve_proxmox_rejette_reponse_cve_mal_formee(monkeypatch):
    monkeypatch.setattr(
        "labpilot.agent.tools.inventaire_os_proxmox",
        lambda: {
            "disponible": True,
            "machines": [
                {
                    "vmid": 101,
                    "nom": "ubuntu-test",
                    "etat_collecte": "collecte_ok",
                    "nom_os": "Ubuntu",
                    "version_id_os": "24.04",
                }
            ],
        },
    )
    monkeypatch.setattr(
        "labpilot.agent.tools.rechercher_cve",
        lambda **kwargs: {"disponible": True, "cve": "format-invalide"},
    )

    resultat = audit_cve_proxmox()

    assert resultat["disponible"] is True
    assert resultat["nombre_machines_auditees"] == 0
    assert resultat["machines"][0]["etat_audit_cve"] == "erreur_recherche_cve"
    assert resultat["machines"][0]["erreur_cve"] == "reponse_invalide"
    normalise = resultat["machines"][0]["resultat_cve_normalise"]
    assert normalise["disponible"] is False
    assert normalise["erreur"] == "reponse_invalide"
    assert normalise["produit"] == "Ubuntu"
    assert normalise["version_detectee"] == "24.04"
    assert normalise["resultats"] == []


def test_audit_cve_proxmox_recherche_cve_pour_os_identifie():
    with (
        patch(
            "labpilot.agent.tools.inventaire_os_proxmox",
            return_value={
                "disponible": True,
                "nombre_vm_qemu_en_fonctionnement": 1,
                "nombre_os_identifies": 1,
                "machines": [
                    {
                        "vmid": 100,
                        "nom": "vm-ubuntu",
                        "noeud": "pve",
                        "etat_collecte": "collecte_ok",
                        "nom_os": "Ubuntu",
                        "version_os": "Ubuntu 24.04.3 LTS",
                        "version_id_os": "24.04",
                        "noyau": "6.8.0",
                    }
                ],
            },
        ),
        patch(
            "labpilot.agent.tools.rechercher_cve",
            return_value={
                "disponible": True,
                "source": "NVD",
                "nombre_resultats": 1,
                "cve": [
                    {
                        "id": "CVE-2025-12345",
                        "applicabilite": "a_verifier",
                    }
                ],
            },
        ) as rechercher_cve_mock,
    ):
        resultat = audit_cve_proxmox()

    rechercher_cve_mock.assert_called_once_with(
        produit="Ubuntu",
        version="24.04",
        limite=20,
    )
    assert resultat["disponible"] is True
    assert len(resultat["machines"]) == 1
    assert resultat["machines"][0]["vmid"] == 100
    assert resultat["machines"][0]["cve"][0]["id"] == "CVE-2025-12345"
    machine = resultat["machines"][0]
    assert machine["source_cve"] == "NVD"
    assert machine["etat_audit_cve"] == "recherche_nvd_terminee"

    normalise = machine["resultat_cve_normalise"]
    assert normalise["disponible"] is True
    assert normalise["produit"] == "Ubuntu"
    assert normalise["version_detectee"] == "24.04"
    assert normalise["source"] == "NVD"
    assert normalise["resultats"][0]["identifiant"] == "CVE-2025-12345"
    assert normalise["resultats"][0]["statut"] == "candidate"
    assert normalise["resultats"][0]["versions_affectees"] == []
    assert resultat["nombre_recherches_nvd_terminees"] == 1
    assert resultat["nombre_connecteurs_securite_termines"] == 0
    assert resultat["nombre_machines_auditees"] == 0


def test_audit_cve_proxmox_continue_apres_erreur_nvd():
    inventaire = {
        "disponible": True,
        "nombre_vm_qemu_en_fonctionnement": 2,
        "nombre_os_identifies": 2,
        "machines": [
            {
                "vmid": 100,
                "nom": "vm-ubuntu",
                "noeud": "pve",
                "etat_collecte": "collecte_ok",
                "nom_os": "Ubuntu",
                "version_os": "Ubuntu 24.04 LTS",
                "version_id_os": "24.04",
                "noyau": "6.8.0",
            },
            {
                "vmid": 101,
                "nom": "vm-debian",
                "noeud": "pve",
                "etat_collecte": "collecte_ok",
                "nom_os": "Debian GNU/Linux",
                "version_os": "Debian GNU/Linux 12",
                "version_id_os": "12",
                "noyau": "6.1.0",
            },
        ],
    }

    with (
        patch(
            "labpilot.agent.tools.inventaire_os_proxmox",
            return_value=inventaire,
        ),
        patch(
            "labpilot.agent.tools.auditer_paquets_debian_proxmox",
            return_value={
                "produit": "Debian",
                "version_detectee": "12",
                "source": "Debian Security Tracker",
                "disponible": True,
                "erreur": None,
                "resultats": [],
            },
        ),
        patch(
            "labpilot.agent.tools.rechercher_cve",
            side_effect=[
                RuntimeError("NVD indisponible"),
                {
                    "disponible": True,
                    "source": "NVD",
                    "nombre_resultats": 1,
                    "cve": [
                        {
                            "id": "CVE-2025-12345",
                            "applicabilite": "a_verifier",
                        }
                    ],
                    "avertissement": "Applicabilité à vérifier.",
                },
            ],
        ) as rechercher_cve_mock,
    ):
        resultat = audit_cve_proxmox()

    assert rechercher_cve_mock.call_count == 1
    assert resultat["disponible"] is True
    assert resultat["nombre_machines_auditees"] == 0
    assert resultat["machines"][0]["etat_audit_cve"] == "erreur_recherche_cve"
    assert (
        resultat["machines"][1]["etat_audit_cve"]
        == "connecteur_securite_termine"
    )
    assert resultat["machines"][1]["source_cve"] == "Debian Security Tracker"
    assert resultat["machines"][1]["cve"] == []

    normalise = resultat["machines"][1]["resultat_cve_normalise"]
    assert normalise["disponible"] is True
    assert normalise["source"] == "Debian Security Tracker"
    assert normalise["resultats"] == []

    normalise_erreur = resultat["machines"][0]["resultat_cve_normalise"]
    assert normalise_erreur["disponible"] is False
    assert normalise_erreur["erreur"] == "erreur_recherche_cve"
    assert normalise_erreur["resultats"] == []
    assert normalise_erreur["produit"] == "Ubuntu"
    assert normalise_erreur["version_detectee"] == "24.04"


def test_audit_cve_proxmox_gere_indisponibilite_proxmox():
    with patch(
        "labpilot.agent.tools.inventaire_os_proxmox",
        side_effect=RuntimeError("Proxmox inaccessible"),
    ):
        resultat = audit_cve_proxmox()

    assert resultat["disponible"] is False
    assert resultat["erreur"] == "inventaire_proxmox_indisponible"
    assert resultat["machines"] == []


def test_audit_cve_proxmox_rejette_limite_invalide():
    with patch("labpilot.agent.tools.inventaire_os_proxmox") as inventaire_mock:
        resultat = audit_cve_proxmox(limite_par_machine=0)

    assert resultat["disponible"] is False
    assert resultat["erreur"] == "limite_par_machine_invalide"
    assert resultat["machines"] == []
    inventaire_mock.assert_not_called()


def test_audit_cve_proxmox_ignore_os_non_identifie():
    inventaire = {
        "disponible": True,
        "nombre_vm_qemu_en_fonctionnement": 1,
        "nombre_os_identifies": 0,
        "machines": [
            {
                "vmid": 102,
                "nom": "vm-inconnue",
                "noeud": "pve",
                "etat_collecte": "os_inconnu",
                "nom_os": None,
                "version_os": None,
                "version_id_os": None,
                "noyau": None,
            }
        ],
    }

    with (
        patch(
            "labpilot.agent.tools.inventaire_os_proxmox",
            return_value=inventaire,
        ),
        patch("labpilot.agent.tools.rechercher_cve") as rechercher_cve_mock,
    ):
        resultat = audit_cve_proxmox()

    rechercher_cve_mock.assert_not_called()
    assert resultat["disponible"] is True
    assert resultat["nombre_machines"] == 1
    assert resultat["nombre_machines_auditees"] == 0
    assert resultat["machines"][0]["vmid"] == 102
    assert resultat["machines"][0]["etat_audit_cve"] == "ignoree_os_non_identifie"
    assert resultat["machines"][0]["cve"] == []


def test_audit_cve_proxmox_est_enregistre_comme_outil():
    assert OUTILS["audit_cve_proxmox"] is audit_cve_proxmox

    definitions = [
        definition["function"]
        for definition in DEFINITIONS_OUTILS
        if definition.get("function", {}).get("name") == "audit_cve_proxmox"
    ]

    assert len(definitions) == 1
    assert "limite_par_machine" in definitions[0]["parameters"]["properties"]


def test_audit_cve_proxmox_ignore_truenas_sans_version_produit():
    with (
        patch(
            "labpilot.agent.tools.inventaire_os_proxmox",
            return_value={
                "disponible": True,
                "machines": [
                    {
                        "vmid": 400,
                        "nom": "truenas",
                        "etat_collecte": "collecte_ok",
                        "nom_os": "Debian GNU/Linux",
                        "version_os": "Debian GNU/Linux 12",
                        "version_id_os": "12",
                        "noyau": "6.12.105-production+truenas",
                    }
                ],
            },
        ),
        patch("labpilot.agent.tools.rechercher_cve") as rechercher_cve_mock,
    ):
        resultat = audit_cve_proxmox()

    machine = resultat["machines"][0]
    rechercher_cve_mock.assert_not_called()
    assert machine["produit_cve"] == "TrueNAS"
    assert machine["etat_audit_cve"] == "ignoree_version_produit_inconnue"
    assert "Debian" in machine["motif_audit_cve"]
    assert machine["cve"] == []
    assert machine["resultat_cve_normalise"] is None


def test_audit_cve_proxmox_ignore_home_assistant_os_sans_source_dediee():
    with (
        patch(
            "labpilot.agent.tools.inventaire_os_proxmox",
            return_value={
                "disponible": True,
                "machines": [
                    {
                        "vmid": 300,
                        "nom": "haos18-2",
                        "etat_collecte": "collecte_ok",
                        "nom_os": "Home Assistant OS 18.2",
                        "version_os": "18.2",
                        "version_id_os": "18.2",
                        "noyau": "6.18.39-haos",
                    }
                ],
            },
        ),
        patch("labpilot.agent.tools.rechercher_cve") as rechercher_cve_mock,
    ):
        resultat = audit_cve_proxmox()

    machine = resultat["machines"][0]
    rechercher_cve_mock.assert_not_called()
    assert machine["produit_cve"] == "Home Assistant OS"
    assert machine["version_produit_cve"] == "18.2"
    assert machine["etat_audit_cve"] == "ignoree_source_produit_non_integree"
    assert machine["cve"] == []
    assert machine["resultat_cve_normalise"] is None


def test_statuts_cve_autorises():
    from labpilot.agent.tools import STATUTS_CVE_AUTORISES

    assert STATUTS_CVE_AUTORISES == {
        "candidate",
        "potentiellement_affectee",
        "affectee_confirmee",
        "non_affectee",
        "correctif_disponible",
        "verification_incomplete",
    }


def test_valider_resultat_connecteur_cve_accepte_resultat_valide():
    from labpilot.agent.tools import valider_resultat_connecteur_cve

    resultat = {
        "produit": "Nextcloud",
        "version_detectee": "35.0.2",
        "source": "avis_securite_fournisseur",
        "disponible": True,
        "erreur": None,
        "resultats": [
            {
                "identifiant": "CVE-2025-12345",
                "versions_affectees": ["35.0.0 à 35.0.2"],
                "version_corrigee": "35.0.3",
                "statut": "candidate",
                "preuve": ["https://example.com/advisory"],
                "date_verification": "2026-10-26",
            }
        ],
    }

    assert valider_resultat_connecteur_cve(resultat) is True

@pytest.mark.parametrize(
    "modification",
    [
        {"produit": ""},
        {"disponible": "oui"},
        {"resultats": "aucun"},
        {"resultats": None},
        {
            "resultats": [
                {
                    "identifiant": "CVE-2025-12345",
                    "versions_affectees": [],
                    "version_corrigee": None,
                    "statut": "statut_inconnu",
                    "preuve": [],
                    "date_verification": None,
                }
            ]
        },
        {"source": ""},
        {"erreur": 123},
        {
            "resultats": [
                {
                    "identifiant": "CVE-2025-12345",
                    "versions_affectees": [],
                    "version_corrigee": None,
                    "statut": None,
                    "preuve": [],
                    "date_verification": None,
                }
            ]
        },
        {
            "resultats": [
                {
                    "identifiant": "CVE-2025-12345",
                    "versions_affectees": [],
                    "version_corrigee": None,
                    "statut": "candidate",
                    "preuve": [],
                }
            ]
        },
                # Une vulnérabilité confirmée doit avoir des versions affectées
        # et une preuve justificative.
        {
            "resultats": [
                {
                    "identifiant": "CVE-2025-12345",
                    "versions_affectees": [],
                    "version_corrigee": None,
                    "statut": "affectee_confirmee",
                    "preuve": [],
                    "date_verification": "2026-10-26",
                }
            ]
        },
        # Un correctif annoncé doit préciser sa version corrigée
        # et fournir une preuve.
        {
            "resultats": [
                {
                    "identifiant": "CVE-2025-12345",
                    "versions_affectees": ["1.0 à 1.2"],
                    "version_corrigee": None,
                    "statut": "correctif_disponible",
                    "preuve": ["https://example.org/advisory"],
                    "date_verification": "2026-10-26",
                }
            ]
        },
        # Une non-applicabilité doit également être justifiée.
        {
            "resultats": [
                {
                    "identifiant": "CVE-2025-12345",
                    "versions_affectees": [],
                    "version_corrigee": None,
                    "statut": "non_affectee",
                    "preuve": [],
                    "date_verification": "2026-10-26",
                }
            ]
        },
    ],
)
def test_valider_resultat_connecteur_cve_rejette_resultat_invalide(
    modification,
):
    from labpilot.agent.tools import valider_resultat_connecteur_cve

    resultat = {
        "produit": "Nextcloud",
        "version_detectee": "35.0.2",
        "source": "avis_securite_fournisseur",
        "disponible": True,
        "erreur": None,
        "resultats": [],
    }
    resultat.update(modification)

    assert valider_resultat_connecteur_cve(resultat) is False

def test_valider_resultat_connecteur_cve_accepte_source_indisponible():
    from labpilot.agent.tools import valider_resultat_connecteur_cve

    resultat = {
        "produit": "Debian",
        "version_detectee": "13",
        "source": "avis_securite_debian",
        "disponible": False,
        "erreur": "erreur_reseau",
        "resultats": [],
    }

    assert valider_resultat_connecteur_cve(resultat) is True



def test_adapter_resultat_nvd_cve_conserve_les_cve_comme_candidates():
    from labpilot.agent.tools import adapter_resultat_nvd_cve

    configurations = [
        {
            "nodes": [
                {
                    "operator": "OR",
                    "negate": False,
                    "cpeMatch": [
                        {
                            "vulnerable": True,
                            "criteria": "cpe:2.3:a:nextcloud:nextcloud:35.0.2:*:*:*:*:*:*:*",
                            "matchCriteriaId": "test-456",
                        }
                    ],
                }
            ]
        }
    ]

    resultat_nvd = {
        "disponible": True,
        "cve": [
            {
                "id": "CVE-2026-12345",
                "references": ["https://example.org/advisory"],
                "configurations": configurations,
            }
        ],
    }
    resultat = adapter_resultat_nvd_cve(
        resultat_nvd,
        "Nextcloud",
        "35.0.2",
    )

    assert resultat["disponible"] is True
    assert resultat["resultats"][0]["configurations"] == configurations
    assert resultat["erreur"] is None
    assert resultat["produit"] == "Nextcloud"
    assert resultat["version_detectee"] == "35.0.2"
    assert resultat["source"] == "NVD"
    assert resultat["resultats"][0]["identifiant"] == "CVE-2026-12345"
    assert resultat["resultats"][0]["statut"] == "candidate"
    assert resultat["resultats"][0]["versions_affectees"] == []
    assert resultat["resultats"][0]["version_corrigee"] is None
    assert resultat["resultats"][0]["preuve"] == [
        "https://example.org/advisory"
    ]


def test_adapter_resultat_nvd_cve_gere_une_source_indisponible():
    from labpilot.agent.tools import adapter_resultat_nvd_cve

    resultat = adapter_resultat_nvd_cve(
        {
            "disponible": False,
            "erreur": "erreur_reseau",
            "cve": [],
        },
        "Debian",
        "13",
    )

    assert resultat["disponible"] is False
    assert resultat["erreur"] == "erreur_reseau"
    assert resultat["resultats"] == []


def test_adapter_resultat_nvd_cve_normalise_erreur_absente():
    from labpilot.agent.tools import (
        adapter_resultat_nvd_cve,
        valider_resultat_connecteur_cve,
    )

    resultat = adapter_resultat_nvd_cve(
        {
            "disponible": False,
            "erreur": "",
            "cve": [],
        },
        "Debian",
        "13",
    )

    assert resultat["disponible"] is False
    assert resultat["erreur"] == "source_indisponible"
    assert resultat["resultats"] == []
    assert valider_resultat_connecteur_cve(resultat) is True


def test_adapter_resultat_nvd_cve_reponse_mal_formee():
    from labpilot.agent.tools import (
        adapter_resultat_nvd_cve,
        valider_resultat_connecteur_cve,
    )

    resultat = adapter_resultat_nvd_cve(
        {"disponible": True, "cve": "format_invalide"},
        "Debian",
        "13",
    )

    assert resultat["disponible"] is False
    assert resultat["erreur"] == "reponse_invalide"
    assert resultat["resultats"] == []
    assert valider_resultat_connecteur_cve(resultat) is True


def test_adapter_resultat_nvd_cve_produit_vide():
    from labpilot.agent.tools import (
        adapter_resultat_nvd_cve,
        valider_resultat_connecteur_cve,
    )

    resultat = adapter_resultat_nvd_cve(
        {"disponible": False, "erreur": "erreur_reseau"},
        "",
        "13",
    )

    assert resultat["disponible"] is False
    assert resultat["erreur"] == "erreur_reseau"
    assert resultat["produit"] == "inconnu"
    assert valider_resultat_connecteur_cve(resultat) is True


def test_adapter_resultat_nvd_cve_erreur_respecte_le_contrat():
    from labpilot.agent.tools import (
        adapter_resultat_nvd_cve,
        valider_resultat_connecteur_cve,
    )

    resultat = adapter_resultat_nvd_cve(
        {"disponible": False, "erreur": "erreur_reseau"},
        "Debian",
        "13",
    )

    assert resultat["disponible"] is False
    assert resultat["erreur"] == "erreur_reseau"
    assert resultat["resultats"] == []
    assert valider_resultat_connecteur_cve(resultat) is True


def test_finaliser_resultat_connecteur_cve_champs_invalides():
    from labpilot.agent.tools import (
        finaliser_resultat_connecteur_cve,
        valider_resultat_connecteur_cve,
    )

    resultat = finaliser_resultat_connecteur_cve({
        "produit": None,
        "version_detectee": 13,
        "source": [],
        "disponible": False,
        "erreur": "reponse_invalide",
        "resultats": [],
    })

    assert resultat["disponible"] is False
    assert resultat["erreur"] == "contrat_invalide"
    assert valider_resultat_connecteur_cve(resultat) is True


def test_audit_cve_proxmox_normalise_erreur_nvd_non_textuelle():
    from unittest.mock import patch

    inventaire = {
        "disponible": True,
        "machines": [
            {
                "vmid": 101,
                "nom": "ubuntu-test",
                "etat_collecte": "collecte_ok",
                "nom_os": "Ubuntu",
                "version_id_os": "24.04",
            }
        ],
    }

    with (
        patch(
            "labpilot.agent.tools.inventaire_os_proxmox",
            return_value=inventaire,
        ),
        patch(
            "labpilot.agent.tools.rechercher_cve",
            return_value={
                "disponible": False,
                "erreur": 123,
            },
        ),
    ):
        resultat = audit_cve_proxmox()

    machine = resultat["machines"][0]
    assert machine["erreur_cve"] == "reponse_indisponible"
    assert (
        machine["resultat_cve_normalise"]["erreur"]
        == "reponse_indisponible"
    )


def test_identifier_systeme_debian():
    systeme = identifier_systeme("Debian GNU/Linux", "13", "6.12.107")

    assert systeme.famille == "linux"
    assert systeme.produit == "Debian"
    assert systeme.version == "13"
    assert systeme.connecteur == "debian"


def test_identifier_systeme_windows_server():
    systeme = identifier_systeme("Microsoft Windows Server 2022", "21H2")

    assert systeme.famille == "windows"
    assert systeme.produit == "Microsoft Windows Server 2022"
    assert systeme.connecteur is None


def test_identifier_systeme_truenas():
    systeme = identifier_systeme(
        "Debian GNU/Linux",
        "12",
        "6.12.105-production+truenas",
        "truenas",
    )

    assert systeme.produit == "TrueNAS"
    assert systeme.connecteur == "truenas"


def test_identifier_systeme_inconnu():
    systeme = identifier_systeme("Distribution Exemple", "1.0")

    assert systeme.produit == "Distribution Exemple"
    assert systeme.connecteur is None


def test_connecteur_absent_non_disponible():
    systeme = identifier_systeme("Microsoft Windows Server 2022", "21H2")

    assert systeme.connecteur is None
    assert connecteur_disponible(systeme) is False


def test_connecteur_disponible_si_enregistre(monkeypatch):
    def faux_connecteur():
        pass

    monkeypatch.setitem(
        CONNECTEURS_SECURITE,
        "debian",
        faux_connecteur,
    )

    systeme = identifier_systeme("Debian GNU/Linux", "13")

    assert connecteur_disponible(systeme) is True


def test_audit_cve_proxmox_conserve_windows_sans_connecteur():
    inventaire = {
        "disponible": True,
        "machines": [
            {
                "vmid": 500,
                "nom": "windows-server",
                "etat_collecte": "collecte_ok",
                "nom_os": "Microsoft Windows Server 2022",
                "version_os": "Microsoft Windows Server 2022",
                "version_id_os": "21H2",
                "noyau": "10.0.20348",
            }
        ],
    }

    with (
        patch(
            "labpilot.agent.tools.inventaire_os_proxmox",
            return_value=inventaire,
        ),
        patch("labpilot.agent.tools.rechercher_cve") as rechercher_cve_mock,
    ):
        resultat = audit_cve_proxmox()

    rechercher_cve_mock.assert_not_called()

    assert resultat["disponible"] is True
    assert len(resultat["machines"]) == 1

    machine = resultat["machines"][0]
    assert machine["vmid"] == 500
    assert machine["cve"] == []
    assert machine["resultat_cve_normalise"] is None
    assert machine["etat_audit_cve"] != "terminee"


def test_contrat_connecteur_securite_accepte_un_connecteur_callable():
    def connecteur(systeme):
        return {
            "produit": systeme.produit,
            "version_detectee": systeme.version or "inconnue",
            "source": "test",
            "disponible": False,
            "erreur": "source_indisponible",
            "resultats": [],
        }

    contrat: ConnecteurSecurite = connecteur
    systeme = identifier_systeme("Debian GNU/Linux", "13")

    resultat = contrat(systeme)

    assert resultat["produit"] == "Debian"
    assert resultat["version_detectee"] == "13"
    assert resultat["source"] == "test"
    assert resultat["disponible"] is False
    assert resultat["resultats"] == []


def test_executer_connecteur_securite_appelle_le_connecteur(monkeypatch):
    def faux_connecteur(systeme):
        return {
            "produit": systeme.produit,
            "version_detectee": systeme.version or "inconnue",
            "source": "test",
            "disponible": True,
            "erreur": None,
            "resultats": [],
        }

    monkeypatch.setitem(CONNECTEURS_SECURITE, "debian", faux_connecteur)
    systeme = identifier_systeme("Debian GNU/Linux", "13")

    resultat = executer_connecteur_securite(systeme)

    assert resultat["disponible"] is True
    assert resultat["produit"] == "Debian"
    assert resultat["source"] == "test"


def test_executer_connecteur_securite_gere_connecteur_absent():
    systeme = identifier_systeme("Debian GNU/Linux", "13")

    resultat = executer_connecteur_securite(systeme)

    assert resultat["disponible"] is False
    assert resultat["erreur"] == "connecteur_indisponible"
    assert resultat["resultats"] == []


def test_executer_connecteur_securite_gere_exception(monkeypatch):
    def connecteur_en_erreur(systeme):
        raise RuntimeError("détail interne")

    monkeypatch.setitem(
        CONNECTEURS_SECURITE,
        "debian",
        connecteur_en_erreur,
    )
    systeme = identifier_systeme("Debian GNU/Linux", "13")

    resultat = executer_connecteur_securite(systeme)

    assert resultat["disponible"] is False
    assert resultat["erreur"] == "erreur_execution_connecteur"
    assert resultat["resultats"] == []



def test_audit_cve_proxmox_priorise_connecteur_enregistre(monkeypatch):
    from labpilot.agent.tools import audit_cve_proxmox

    inventaire = {
        "disponible": True,
        "machines": [
            {
                "vmid": 101,
                "nom": "vm-debian",
                "etat_collecte": "collecte_ok",
                "nom_os": "Debian GNU/Linux",
                "version_os": "Debian GNU/Linux 13",
                "version_id_os": "13",
                "noyau": "6.12.0",
            }
        ],
    }

    appels = []

    def faux_connecteur(systeme):
        appels.append(systeme)
        return {
            "produit": systeme.produit,
            "version_detectee": systeme.version or "inconnue",
            "source": "connecteur_test",
            "disponible": True,
            "erreur": None,
            "resultats": [],
        }

    monkeypatch.setitem(
        CONNECTEURS_SECURITE,
        "debian",
        faux_connecteur,
    )

    with (
        patch(
            "labpilot.agent.tools.inventaire_os_proxmox",
            return_value=inventaire,
        ),
        patch("labpilot.agent.tools.rechercher_cve") as recherche_nvd,
    ):
        resultat = audit_cve_proxmox()

    recherche_nvd.assert_not_called()
    assert len(appels) == 1
    assert appels[0].produit == "Debian"

    machine = resultat["machines"][0]
    assert machine["resultat_cve_normalise"]["source"] == "connecteur_test"
    assert machine["resultat_cve_normalise"]["disponible"] is True
    assert resultat["nombre_connecteurs_securite_termines"] == 1
    assert resultat["nombre_recherches_nvd_terminees"] == 0
    assert resultat["nombre_machines_auditees"] == 0
