# Vérifications manuelles de l’environnement réel

Réservées au compte Linux `ubuntu`, depuis un terminal et après autorisation
humaine explicite pour le contrôle choisi. Aucune exécution par Codex, par
`labpilot-dev`, en CI ou depuis le catalogue. Chaque lancement demande `OUI`.

Depuis la racine du projet, choisir une seule commande. Depuis un autre
répertoire, utiliser les chemins absolus de l’interpréteur et du script.

| Commande | Contrôle |
|---|---|
| `.venv/bin/python tests-env/configuration.py` | Configuration des deux services et chargement de la CA Proxmox, sans requête |
| `.venv/bin/python tests-env/home_assistant.py` | Un [GET /api/](https://contributors.home-assistant.io/core/internals/rest-api/) |
| `.venv/bin/python tests-env/proxmox.py` | Un [GET /api2/json/version](https://github.com/proxmox/pve-manager/blob/master/PVE/API2.pm) |

Le fichier `.env` à la racine du projet doit appartenir à `ubuntu`, en mode
0400 ou 0600, sans lien. Utiliser des valeurs littérales uniques et des URL
de base sans chemin. Chaque contrôle distant lit les paramètres de son service.

- Home Assistant utilise `HOME_ASSISTANT_URL` et `HOME_ASSISTANT_TOKEN`.
  En HTTP, le jeton circule en clair. Une seconde confirmation `HTTP` est
  obligatoire. Privilégier HTTPS.
- Proxmox utilise `PROXMOX_URL` en HTTPS, `PROXMOX_TOKEN_ID` au format
  `utilisateur@realm!nom`, `PROXMOX_TOKEN_SECRET` et `certs/proxmox-root-ca.pem`.

Les clients refusent les redirections et ignorent les proxys implicites.
En HTTPS, le certificat et le nom du serveur sont vérifiés. Désactiver toute
journalisation des clés TLS. Un succès distant confirme uniquement l’accès
à la route interrogée. Le contrôle local ne valide pas les droits distants.

| Code | Résultat |
|---|---|
| 0 | Succès |
| 1 | Exécution refusée |
| 2 | Configuration invalide, y compris CA locale absente ou illisible |
| 3 | Authentification refusée (401) |
| 4 | Permissions insuffisantes (403) |
| 5 | Erreur TLS |
| 6 | Connexion impossible, redirection, autre erreur HTTP ou réponse invalide |
