import os

from dotenv import load_dotenv


load_dotenv()

# Configuration d'Ollama
OLLAMA_URL = os.getenv("OLLAMA_URL")
OLLAMA_ALLOWED_ENDPOINTS = os.getenv("OLLAMA_ALLOWED_ENDPOINTS")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL")

# Configuration de Home Assistant
HOME_ASSISTANT_URL = os.getenv("HOME_ASSISTANT_URL")
HOME_ASSISTANT_TOKEN = os.getenv("HOME_ASSISTANT_TOKEN")

# Configuration des Proxmox VE
PROXMOX_URL = os.getenv("PROXMOX_URL")
PROXMOX_TOKEN_ID = os.getenv("PROXMOX_TOKEN_ID")
PROXMOX_TOKEN_SECRET = os.getenv("PROXMOX_TOKEN_SECRET")


def variables_truenas():
    """Lire les paramètres après le chargement central du fichier .env."""
    return {nom: os.getenv("TRUENAS_" + nom, "") for nom in (
        "URL", "URL_AUTORISEE", "IP", "UTILISATEUR", "CLE_API", "CA_FILE",
    )}
