from labpilot.commun.configuration import OLLAMA_ALLOWED_ENDPOINTS, OLLAMA_MODEL, OLLAMA_URL
from .ollama_securite import _echanger, _refuser, autoriser_origine, preparer_connexion
from labpilot.agent.tools import DEFINITIONS_OUTILS


def valider_configuration_ollama():
    return autoriser_origine(OLLAMA_URL, OLLAMA_ALLOWED_ENDPOINTS)


def interroger_ollama(messages: list[dict[str, str]]) -> dict:
    origine = valider_configuration_ollama()
    plan = preparer_connexion(origine)
    payload = {
        "model": OLLAMA_MODEL,
        "messages": messages,
        "tools": DEFINITIONS_OUTILS,
        "stream": False,
        "think": False,
    }
    resultat = _echanger(origine, plan, "chat", payload)
    if not isinstance(resultat, dict) or not isinstance(resultat.get("message"), dict):
        _refuser("ollama_reponse_invalide")
    return resultat["message"]
