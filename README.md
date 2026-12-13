# LabPilot

> Agent IA local pour la supervision, l'analyse et, à terme, l'automatisation contrôlée d'une infrastructure Homelab.

**État du projet :** développement actif — agent en lecture seule.

---

## Sommaire

- [Vision et principes](#-vision-et-principes)
- [Architecture](#-architecture)
- [Fonctionnement de l'agent](#-fonctionnement-de-lagent)
- [Outils disponibles](#-outils-disponibles)
- [Prérequis](#-prérequis)
- [Installation](#-installation)
- [Configuration](#-configuration)
  - [Ollama](#ollama)
- [Intégration Proxmox](#-intégration-proxmox)
- [Sécurité Proxmox : rôle, ACL et token API](#-sécurité-proxmox--rôle-acl-et-token-api)
- [Certificat TLS de Proxmox](#-certificat-tls-de-proxmox)
- [Outils réseau](#outils-réseau)
- [Lancement et utilisation](#-lancement-et-utilisation)
- [Tests et validation](#-tests-et-validation)
- [Dépannage](#-dépannage)
- [Sécurité générale](#-sécurité-générale)
- [Feuille de route](#-feuille-de-route)
- [Structure du projet](#-structure-du-projet)
- [Licence et contribution](#-licence-et-contribution)
- [Veille, météo, CVE et pentest](#-veille-météo-cve-et-pentest)
- [État actuel du projet](#-état-actuel-du-projet)

---

## 🎯 Vision et principes

LabPilot est un agent IA local conçu pour observer une infrastructure Homelab, collecter des informations, les analyser et les présenter en langage naturel.

L'évolution prévue est progressive :

1. Observer l'infrastructure.
2. Comprendre les informations collectées.
3. Détecter des incohérences et des problèmes.
4. Expliquer les résultats.
5. Proposer des actions.
6. Demander une confirmation avant toute action autorisée.
7. Exécuter l'action et vérifier son résultat.

La priorité actuelle est la **supervision en lecture seule**.

Les principes fondamentaux sont :

- exécution locale des modèles IA ;
- séparation entre orchestration et exécution des outils ;
- composants indépendants et testables ;
- permissions minimales ;
- secrets exclus du dépôt Git ;
- documentation des opérations nécessaires à la reproduction de l'installation ;
- aucune action d'administration sans contrôle explicite.

---

## 🏗️ Architecture

Le terminal de LabPilot repose sur une architecture mixte TypeScript et Python.

```text
Utilisateur
    |
    v
Orchestrateur TypeScript
    |
    +------ OllamaClient ------> API Ollama ------> Modèle local
    |
    +------ Catalogue des outils
                  |
                  v
             executerOutil()
                  |
                  v
               PontPython
                  |
                  v
          Processus Python persistant
                  |
                  v
             Outils Python
                  |
          +-------+--------+
          |       |        |
          v       v        v
       Système   GPU   Homelab
                         |
                    +----+----+
                    |         |
                    v         v
                Home      Proxmox
               Assistant
```

### TypeScript et Node.js

TypeScript prend en charge :

- l'orchestration de l'agent ;
- les échanges avec Ollama ;
- la déclaration des outils accessibles au modèle ;
- la boucle d'appels d'outils ;
- l'historique des conversations ;
- la persistance SQLite ;
- la projection des résultats réseau pour limiter leur volume dans les requêtes Ollama.

### Python

Python reste utilisé pour :

- l’exécution des outils et les collectes techniques ;
- la supervision du système et du GPU ;
- les connecteurs Home Assistant, Proxmox et les sources d’avis de sécurité ;
- la normalisation des résultats, les contrats métier et les preuves.

Le script [`labpilot.py`](labpilot.py) lance une démonstration autonome de
l’agent Python. Le terminal interactif utilise l’orchestrateur TypeScript
et son propre catalogue.

### Pont TypeScript → Python

Le pont Python est un processus persistant utilisant un protocole JSON Lines :

- une requête JSON par ligne ;
- une réponse JSON par ligne ;
- transmission des arguments ;
- retour du résultat ou d'une erreur ;
- gestion contrôlée du cycle de vie du processus.

Le pont et le résolveur supervisé par Node.js utilisent
[`src/bridge/environnement-python.ts`](src/bridge/environnement-python.ts) pour retrouver
la racine à partir de l’emplacement du module. Ils utilisent l’interpréteur
de la `.venv` du projet, indépendamment du répertoire courant et sans repli
vers Python système. Le pont démarre avec `python -m labpilot.bridge` depuis la racine du projet comme répertoire
de travail. Le lancement complet de l’application reste à effectuer depuis
la racine, notamment pour la configuration `.env` de Node.js et le fichier SQLite.

Les exécutions sont actuellement séquentielles. L'orchestrateur applique une limite de 10 itérations afin d'éviter les boucles incontrôlées d'appels d'outils.

---

## 🧠 Fonctionnement de l'agent

L’orchestrateur transmet à Ollama les définitions des outils et une vue de l’historique. Cette vue applique le [budget des résultats réseau](#budget-de-présentation-des-résultats-réseau-à-ollama).

Lorsque le modèle demande un outil :

1. TypeScript vérifie que l’outil est déclaré et valide les arguments des outils réseau.
2. La demande autorisée par le catalogue est transmise au pont Python.
3. Python exécute l'outil.
4. Le résultat est retourné à TypeScript.
5. Le résultat est ajouté à l'historique.
6. L'orchestrateur sollicite à nouveau le modèle.
7. Le cycle continue jusqu'à une réponse finale ou à l'atteinte de la limite d'itérations.

Le modèle ne doit pas être considéré comme une source de vérité pour les données techniques. Lorsqu'un outil fournit des compteurs ou des résultats structurés, ceux-ci doivent être privilégiés et leur cohérence vérifiée.

Les erreurs fonctionnelles des outils peuvent être transmises au modèle. Les erreurs techniques du pont doivent être traitées séparément.

### Historique des conversations

L'historique est géré par `HistoriqueMessages` et les composants de dépôt de conversations.

La persistance actuelle repose sur SQLite :

```text
data/labpilot.db
```

Le terminal conserve les messages utilisateur, les réponses de l’assistant,
les appels d’outils et leurs résultats originaux. À la reprise, l’historique
est rechargé et la vue envoyée à Ollama est recalculée.

Le répertoire `data/` contient des données locales et ne doit pas être versionné.

---

## 🧰 Outils disponibles

Le [registre Python](labpilot/agent/tools.py) publie **14 outils**.
Le [catalogue utilisé par l’orchestrateur TypeScript](src/labpilot.ts)
en expose **13**, tous exécutés via le pont Python.

| Outil | Responsabilité | Python | Orchestrateur TypeScript |
| --- | --- | --- | --- |
| `heure_actuelle` | Obtenir l’heure courante. | Oui | Oui |
| `heure_dans` | Calculer une heure future. | Oui | Oui |
| `etat_systeme` | Consulter les informations du système. | Oui | Oui |
| `etat_gpu` | Consulter les GPU NVIDIA visibles. | Oui | Oui |
| `etat_ollama` | Consulter la version, les modèles installés et les modèles chargés du serveur Ollama configuré. | Oui | Oui |
| `etat_home_assistant` | Lire la version et les compteurs d’entités de Home Assistant. | Oui | Oui |
| `etat_proxmox` | Consulter les nœuds et machines visibles du cluster Proxmox. | Oui | Oui |
| `inventaire_os_proxmox` | Lire les informations OS des VM QEMU actives via le Guest Agent. | Oui | Oui |
| `rechercher_cve` | Rechercher des CVE candidates dans NVD à partir d’un produit et d’une version. | Oui | Oui |
| `audit_cve_proxmox` | Auditer les VM QEMU actives via un connecteur spécialisé ou une recherche de CVE candidates. | **Python uniquement** | — |
| `etat_reseau_local` | Consulter les interfaces, adresses et routes de l’espace réseau LabPilot. | Oui | Oui |
| `inventaire_reseau_noeud_proxmox` | Lire la configuration réseau et l’activité rapportée d’un nœud Proxmox visible. | Oui | Oui |
| `inventaire_reseau_invite_proxmox` | Lire la configuration réseau d’un invité et, sur demande, observer ses interfaces. | Oui | Oui |
| `audit_mac_proxmox` | Identifier les doublons MAC déclarés dans les configurations des invités visibles. | Oui | Oui |


---

## 🖥️ Prérequis

L'environnement actuel utilise :

- Linux / Ubuntu ;
- Python et un environnement virtuel ;
- Node.js et npm ;
- TypeScript ;
- Ollama accessible par API ;
- `ip` fourni par iproute2 avec prise en charge de JSON pour l’inventaire réseau local ;
- Git ;
- pytest pour les tests Python.

Les versions exactes doivent être relevées sur la machine lors d'une reconstruction de l'environnement.

---

## 📦 Installation

Depuis la racine du dépôt :

```bash
cd ~/LabPilot
```

### Environnement Python

Si l'environnement virtuel existe déjà :

```bash
source .venv/bin/activate
```

Pour installer les dépendances Python dans un environnement neuf :

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### Dépendances Node.js

```bash
npm ci
```

### Compilation

```bash
npm run typecheck
npm run build
```

---

## ⚙️ Configuration

LabPilot utilise un fichier `.env` local pour les paramètres propres à l'installation.

Le fichier [`.env.example`](.env.example) fournit un modèle avec des valeurs fictives.

Créer le fichier local si nécessaire :

```bash
cp .env.example .env
nano .env
```

Ne pas écraser un `.env` existant contenant une configuration valide.

### Ollama

#### Configuration et migration

Définir explicitement les deux variables dans le `.env` local. Une ancienne
configuration limitée à l’URL et au modèle doit être complétée.

- `OLLAMA_URL` sélectionne l’unique origine opérationnelle pour les deux clients
  conversationnels et pour `etat_ollama`.
- `OLLAMA_ALLOWED_ENDPOINTS` définit les origines autorisées, séparées par des
  virgules. Elles restent des choix possibles, sans sélection automatique ni
  destination de secours.
- `OLLAMA_MODEL` indique le modèle demandé par les agents. L’exemple utilise
  `qwen3:8b`.
- `OLLAMA_BUDGET_RESULTATS_RESEAU_OCTETS` règle la vue réseau TypeScript.
  La valeur par défaut est 2048 octets par requête. Voir le
  [budget de présentation](#budget-de-présentation-des-résultats-réseau-à-ollama).

Les deux variables de destination peuvent résider dans le même `.env`. Leur
séparation est logique. Le même administrateur peut actuellement modifier
les deux valeurs.

| Exemple fictif | `OLLAMA_URL` | `OLLAMA_ALLOWED_ENDPOINTS` |
| --- | --- | --- |
| IPv4 locale | `http://127.0.0.1:11434` | `http://127.0.0.1:11434` |
| IPv4 privée distante | `http://10.23.45.67:11434` | `http://10.23.45.67:11434` |
| IPv6 ULA | `http://[fd12:3456:789a::10]:11434` | `http://[fd12:3456:789a::10]:11434` |
| DNS privé | `http://ollama.exemple.test:11434` | `http://ollama.exemple.test:11434` |
| HTTPS avec DNS | `https://ollama.exemple.test:443` | `https://ollama.exemple.test:443` |
| Plusieurs origines | `https://ollama.exemple.test:443` | `https://ollama.exemple.test:443,http://127.0.0.1:11434` |

#### Autorisation des origines

L’origine canonique doit correspondre exactement à une entrée autorisée.
Le schéma `http` ou `https` en minuscules et le port explicite (1 à 65535,
sans zéro initial) sont obligatoires. Un seul slash final est facultatif.
Les espaces ASCII extérieurs aux entrées de la liste sont tolérés. Une
entrée vide, une origine invalide ou un doublon après normalisation invalide
la politique entière. Les identifiants intégrés à l’URL, chemins, requêtes,
fragments, antislashs et caractères encodés sont refusés.

- Les IP littérales admissibles couvrent `10.0.0.0/8`, `172.16.0.0/12`,
  `192.168.0.0/16`, `127.0.0.0/8`, `fc00::/7` et `::1`. Une IPv4 utilise
  quatre octets décimaux sans zéro initial. Une IPv6 est entre crochets, sans
  zone ni terminaison IPv4 à points. Les formes IPv4 mappées ou encapsulées
  sont refusées.
- Les noms DNS comportent au moins deux labels ASCII de 1 à 63 caractères,
  pour 253 caractères au maximum hors point final. Chaque label commence et
  finit par un caractère alphanumérique et peut contenir des tirets. Le dernier
  label commence par une lettre. La casse et un point final sont normalisés.
  Les noms courts, `localhost`, le suffixe `.localhost`, les labels `xn--`
  et les jokers sont refusés. Une autorisation DNS est distincte d’une
  autorisation IP, même si les destinations coïncident.

#### Résolution et connexions

Pour un nom DNS autorisé, LabPilot soumet le nom absolu (avec point final)
au résolveur système via `getaddrinfo`. Le résultat dépend de la configuration
du système, qui peut notamment utiliser les fichiers d’hôtes, NSS ou une
infrastructure DNS privée comme Pi-hole. Une IP littérale évite la résolution.

Les deux runtimes partagent le programme Python de résolution et le
supervisent séparément. Le budget DNS est de trois secondes, avec au plus
64 adresses et un canal interne de 8 Kio. Une réponse vide, invalide, hors
délai ou contenant une adresse interdite invalide toute la résolution. Les
plages explicites s’appliquent aux réponses DNS, avec exclusion du bouclage
IPv4 et IPv6. Les zones IPv6 sont refusées. Après déduplication, LabPilot
prend la première adresse dans l’ordre IPv4 puis IPv6, par valeur numérique
croissante dans chaque famille. Il n’y a ni cache applicatif ni seconde
résolution après sélection, ni repli vers une autre adresse.

Chaque superviseur suit au plus un enfant et refuse une nouvelle résolution
tant que sa terminaison reste incertaine. Python tente une récupération
bornée à 200 ms après terminaison forcée, puis confie l’attente à un fil
d’arrière-plan si nécessaire. Node.js attend la fermeture de l’enfant de
façon asynchrone. La création et la récupération dépendent du système.
Un enfant bloqué dans le noyau peut retarder la reprise.

#### HTTP et HTTPS

Les clients se connectent directement à l’IP et au port retenus, contrôlent
le pair avant l’émission HTTP et conservent le `Host` canonique avec le port
explicite. Les connexions sont à usage unique. Les redirections, les proxies
implicites et les reconnexions implicites sont refusés.

En HTTPS, la chaîne de confiance et le SAN exact sont contrôlés avant
l’émission HTTP. Pour une origine DNS, le nom approuvé sert au SNI et au
contrôle du SAN DNS, sans joker ni repli vers le Common Name. Pour une IP,
le SAN IP doit correspondre à l’adresse. Python et Node.js utilisent
leurs magasins de confiance. Une autorité privée peut devoir être installée
ou configurée séparément dans les deux environnements.

HTTP ne chiffre pas les échanges et n’authentifie pas cryptographiquement
le serveur. Une résolution compromise peut diriger une origine HTTP vers
un autre hôte privé admissible. Privilégier HTTPS pour les destinations
distantes. En production, la politique applicative doit être complétée par
un filtrage réseau sortant.

#### Consultation de l’état Ollama

`etat_ollama()` utilise l’origine configurée et un seul plan de connexion
par invocation, avec au maximum une résolution DNS. Il consulte successivement
`GET /api/version`, `GET /api/tags` et `GET /api/ps`. Chaque GET utilise une
nouvelle connexion, avec un délai de socket de cinq secondes. Les trois
lectures successives ne constituent pas un instantané atomique et le délai
de socket ne plafonne pas la durée globale de l’appel.

Le résultat nominal conserve `disponible`, `version`, `modeles` et
`modeles_actifs`. Une liste vide signifie que l’API a effectivement renvoyé
une liste vide. Une erreur interrompt les lectures et remonte par le contrat
d’erreur du pont, sans résultat partiel.

#### Limites d’exploitation Ollama

Les suites utilisent des sources fictives. Les équipements réels et la
chaîne TLS du déploiement restent à valider après autorisation. Les requêtes
conversationnelles n’ont pas de délai global absolu ni de plafond global de
taille des réponses HTTP. Les protections applicatives supposent un runtime
et une administration de confiance. Les options de lancement Node.js,
dont `--tls-keylog` via la ligne de commande ou `NODE_OPTIONS`, peuvent
activer l’écriture des clés de session TLS. Cette journalisation relève de
la configuration du processus de production.

### Home Assistant

- `HOME_ASSISTANT_URL` définit l'URL de base du serveur Home Assistant. Renseigner directement l'URL finale, car les redirections HTTP sont refusées.
- `HOME_ASSISTANT_TOKEN` contient le jeton d'accès utilisé dans l'en-tête `Authorization: Bearer`. Conserver sa valeur dans la configuration locale.

Les URL `http://` et `https://` sont prises en charge. Avec HTTPS, le client Python conserve la vérification TLS standard du certificat et du nom du serveur. Utiliser HTTPS lorsque c'est possible pour chiffrer le transport du jeton.

L'outil `etat_home_assistant` fonctionne strictement en lecture seule. Il appelle `GET /api/config` pour lire la version, puis `GET /api/states` pour lire les entités, avec un délai de 10 secondes par appel. La configuration doit être un objet contenant une version textuelle non vide. Les états doivent former une liste d'objets dont chaque `entity_id` contient un domaine et un identifiant non vides séparés par un point.

Le résultat conserve les champs `disponible`, `version`, `nombre_entites` et `entites_par_domaine`. Les entités sont comptées et regroupées par domaine. Une liste vide donne un total de zéro. Un échec de l'un des appels ou d'une validation déclenche une erreur globale, sans résultat partiel.

### Proxmox

Renseigner ces trois variables dans la configuration locale. Valeurs fictives :

```dotenv
PROXMOX_URL=https://proxmox.example:8006
PROXMOX_TOKEN_ID=labpilot-exemple@pve!consultation
PROXMOX_TOKEN_SECRET=<SECRET_FICTIF>
```

- `PROXMOX_URL` est l'URL de base HTTPS finale. Utiliser un hôte couvert par le certificat et le port réellement configuré (`8006` est le port habituel). LabPilot ajoute les routes `/api2/json/…`. Exclure les identifiants intégrés à l'URL, les paramètres de requête, le fragment, les espaces et les antislashs. Les redirections sont refusées.
- `PROXMOX_TOKEN_ID` est l'identifiant complet, au format `utilisateur@realm!nom-du-token`.
- `PROXMOX_TOKEN_SECRET` est le secret associé à ce token. L'identifiant et le secret doivent contenir uniquement des caractères ASCII imprimables, sans espace.

LabPilot construit l'en-tête `Authorization: PVEAPIToken=<IDENTIFIANT_FICTIF>=<SECRET_FICTIF>`. Garder le vrai secret dans la configuration locale. Ne jamais le copier dans le README, dans `.env.example`, dans l'historique du shell ou dans Git. Le [fichier CA](#-certificat-tls-de-proxmox) est configuré séparément.

---

## 🖥️ Intégration Proxmox

Le terminal TypeScript expose `etat_proxmox` et `inventaire_os_proxmox`, deux outils sans paramètre également déclarés côté Python. `audit_cve_proxmox` est enregistré côté Python uniquement. Le collecteur de paquets Debian est un composant interne à cet audit.

### État du cluster

`etat_proxmox` effectue un `GET /api2/json/cluster/resources`. Le résultat porte sur les ressources visibles avec le token configuré. Il contient :

- `disponible`, `nombre_noeuds` et `noeuds`. Chaque nœud contient `nom`, `etat`, `cpu_pourcent`, `memoire_utilisee_mo` et `memoire_totale_mo`.
- `nombre_machines` et `machines`. Chaque machine contient les mêmes métriques CPU et mémoire, ainsi que `type` (`VM` pour QEMU ou `conteneur` pour LXC), `id` (VMID), `identifiant` (identifiant de ressource), `tags`, `nom`, `noeud` et `etat`.
- `machines_par_type`, `machines_par_etat` et `machines_par_type_et_etat`. Utiliser ces agrégats pour les totaux. Pour chaque type présent, le compteur croisé inclut `running`, `stopped` et `unknown`, avec zéro si nécessaire.

Le CPU est exprimé en pourcentage arrondi à une décimale. Les champs mémoire suffixés `_mo` sont des valeurs entières en Mio, calculées en divisant les octets par `1024²`. Les métriques absentes valent `null`, comme un nom de machine indisponible. `running` indique une machine en cours d'exécution et `stopped` une machine arrêtée. Un état explicitement nul devient `unknown` et une clé d'état absente donne `inconnu`. Les états indéterminés restent distincts de `stopped`.

Extrait fictif des compteurs d'une collecte réussie :

```json
{
  "disponible": true,
  "nombre_noeuds": 1,
  "nombre_machines": 2,
  "machines_par_type": {"VM": 2},
  "machines_par_etat": {"running": 1, "unknown": 1},
  "machines_par_type_et_etat": {"VM": {"running": 1, "stopped": 0, "unknown": 1}}
}
```

### Inventaire des systèmes d'exploitation des VM

`inventaire_os_proxmox` commence par `GET /api2/json/cluster/resources`, puis appelle successivement `GET /api2/json/nodes/{node}/qemu/{vmid}/agent/get-osinfo` pour les VM QEMU dont l'état est `running` et dont les identifiants sont valides. L'agent invité doit être activé et joignable. Les conteneurs LXC et les VM hors exécution sont exclus.

Le résultat contient `disponible`, `nombre_vm_qemu_en_fonctionnement`, `nombre_os_identifies` et `machines`. Chaque machine contient `vmid`, `nom`, `noeud`, `nom_os`, `version_os`, `version_id_os`, `noyau` et `etat_collecte`. Les informations OS manquantes valent `null`.

| `etat_collecte` | Signification |
| --- | --- |
| `collecte_ok` | Un nom d'OS a été obtenu. La version ou le noyau peuvent manquer. |
| `os_inconnu` | La réponse ne fournit aucun nom d'OS utilisable par l'outil. |
| `identifiants_invalides` | Le nœud ou le VMID est invalide. L'outil passe à la VM suivante. |
| `erreur_api` | Authentification, permissions, TLS ou redirection refusée pour cette VM. |
| `agent_indisponible` | Échec de connexion, délai dépassé ou autre erreur HTTP de la requête à l'agent. |
| `reponse_os_invalide` | Le JSON ou la structure de la réponse OS est invalide. |

Une collecte complète identifie tous les OS attendus. Lors d'une collecte partielle, `disponible` reste à `true` et les VM en échec restent dans `machines`. Pour une erreur traitée sur la requête OS, `diagnostic_collecte` fournit un `code` et un `message` assaini. `os_inconnu` et `identifiants_invalides` sont renvoyés sans ce champ.

Extrait fictif d'une collecte partielle, limité au résultat de la VM en échec :

```json
{
  "vmid": 102,
  "nom": "vm-exemple",
  "noeud": "pve-exemple",
  "nom_os": null,
  "version_os": null,
  "version_id_os": null,
  "noyau": null,
  "etat_collecte": "erreur_api",
  "diagnostic_collecte": {
    "code": "permissions",
    "message": "Permissions Proxmox insuffisantes (HTTP 403)."
  }
}
```

Si l'inventaire initial du cluster échoue, les deux outils renvoient une erreur globale dans l'enveloppe du pont, avec `success: false` et `error.type` / `error.message`. Pour un refus d'authentification, par exemple :

```json
{
  "success": false,
  "error": {
    "type": "RuntimeError",
    "message": "Authentification Proxmox refusée (HTTP 401)."
  }
}
```

### Délais et limites

Le délai du transport est de 10 secondes **par appel HTTP**. L'inventaire OS interroge les VM successivement. Sa durée totale dépend donc du nombre de VM et du temps de réponse de chaque appel.

Le collecteur Debian lance une commande fixe de consultation des paquets, `/usr/bin/dpkg-query`, via le Guest Agent. Après réception du PID, il démarre une fenêtre de suivi de 30 secondes par défaut et attend par défaut 0,5 seconde entre deux vérifications tant que le processus se poursuit et qu'il reste du temps. La requête de lancement précède cette fenêtre, et une requête de suivi déjà engagée peut la dépasser. La collecte vérifie le code de retour et rejette une sortie tronquée. L'identification d'un OS, à elle seule, ne détermine pas l'applicabilité d'une CVE.

### Configuration de l'accès

L'intégration nécessite :

1. un utilisateur Proxmox dédié ou explicitement choisi ;
2. un rôle en lecture seule ;
3. une ACL affectée au périmètre approprié ;
4. un token API ;
5. le secret du token dans le fichier `.env` local ;
6. le certificat CA permettant de vérifier le serveur HTTPS.

La création du token et des droits est détaillée dans la section suivante.

---

## 🔐 Sécurité Proxmox : rôle, ACL et token API

Cette section documente les principes à respecter pour configurer l'accès de LabPilot à Proxmox.

Les libellés exacts de l'interface peuvent varier selon la version de Proxmox VE.

### 1. Créer ou choisir un utilisateur dédié

Dans l'interface Proxmox, ouvrir :

**Datacenter → Permissions → Users**

Utiliser de préférence un compte technique dédié à LabPilot, plutôt qu'un compte administrateur personnel.

Exemple d'identifiant :

```text
labpilot@pve
```

Cet utilisateur ne doit disposer d'aucun privilège d'administration inutile.

### 2. Comprendre le rôle

Proxmox fournit notamment le rôle prédéfini `PVEAuditor`, destiné à l'audit et à la consultation.

Ce rôle est adapté à un accès de supervision en lecture seule lorsque ses privilèges couvrent les opérations nécessaires à l'outil.

Il ne faut pas lui ajouter de privilèges d'écriture simplement pour résoudre une erreur d'accès.

Si une permission manque, identifier précisément l'API concernée et vérifier le périmètre de l'ACL avant toute modification.

### 3. Comprendre les ACL

Une ACL associe un utilisateur ou un token, un rôle et un chemin de ressources.

Dans l'interface, ouvrir :

**Datacenter → Permissions → Permissions**

Les périmètres possibles comprennent notamment :

- `/` : racine du cluster ;
- `/nodes` : ressources associées aux nœuds ;
- un chemin plus restreint, si les ressources et privilèges nécessaires le permettent.

Le choix du chemin doit correspondre au besoin réel de LabPilot.

Pour une supervision globale du cluster, les droits doivent couvrir les ressources nécessaires à la consultation des nœuds et des machines. Une ACL limitée à un seul nœud ne permet pas nécessairement de superviser tout le cluster.

Ne pas créer plusieurs ACL plus larges que nécessaire pour contourner une erreur dont la cause n'a pas été identifiée.

### 4. Créer un token API

Dans l'interface Proxmox, ouvrir :

**Datacenter → Permissions → API Tokens**

Créer un token pour l'utilisateur technique.

Exemple de nom :

```text
labpilot-readonly
```

L'identifiant complet prend généralement la forme :

```text
labpilot@pve!labpilot-readonly
```

Proxmox affiche le secret lors de la création du token. Il doit être copié immédiatement et stocké de manière sécurisée.

Il ne faut pas compter sur la possibilité de retrouver ultérieurement le secret en clair dans l'interface.

### 5. Comprendre la séparation des privilèges

Lors de la création du token, Proxmox propose une option de séparation des privilèges (*Privilege Separation*).

Son comportement est important :

- lorsque la séparation est activée, les permissions effectives du token sont limitées par celles de son utilisateur et par les droits accordés au token ;
- lorsque la séparation est désactivée, le token utilise les permissions de son utilisateur et il n'est pas possible de considérer le token comme une identité indépendante dotée de droits plus restreints.

Pour un token de supervision, il faut documenter explicitement le mode retenu et vérifier les ACL correspondantes.

**Ne pas supposer qu'un token est en lecture seule uniquement parce que son nom contient `readonly`.** Le nom ne constitue pas un contrôle de sécurité.

### 6. Vérifier les permissions effectives

Avant d'utiliser le token, vérifier :

- l'utilisateur auquel il appartient ;
- le rôle affecté ;
- le chemin de l'ACL ;
- le mode de séparation des privilèges ;
- les permissions effectives de l'utilisateur et du token ;
- l'absence de droits d'écriture inutiles.

#### Matrice des accès

Les noms ci-dessous correspondent aux contrôles des sources publiques de référence. Vérifier les contrôles de chaque route dans l'API de la version installée, puis les ACL effectives du compte et du token sur les ressources retenues. Une réponse de cluster réussie peut contenir un inventaire filtré par les ACL.

| Opération LabPilot | Route sous `/api2/json` | Ressource et permission à vérifier |
| --- | --- | --- |
| Inventaire du cluster pour les deux outils | `GET /cluster/resources` | `VM.Audit` sur `/vms/{vmid}` pour les VM et conteneurs visibles. Vérifier `Sys.Audit` sur `/nodes/{node}` pour les détails des nœuds. |
| Informations OS | `GET /nodes/{node}/qemu/{vmid}/agent/get-osinfo` | Accès informatif au Guest Agent sur `/vms/{vmid}`. Les sources de référence vérifient `VM.GuestAgent.Audit` ou `VM.GuestAgent.Unrestricted`. Privilégier le droit informatif. |
| Lancement de l'inventaire Debian | `POST /nodes/{node}/qemu/{vmid}/agent/exec` | Exécution via le Guest Agent sur `/vms/{vmid}`. Les sources de référence vérifient `VM.GuestAgent.Unrestricted`. |
| Suivi de l'inventaire Debian | `GET /nodes/{node}/qemu/{vmid}/agent/exec-status?pid={pid}` | Statut du processus invité sur la même VM. Les sources de référence vérifient également `VM.GuestAgent.Unrestricted`. |

Le collecteur de paquets Debian est interne à l’[audit CVE Python](#audit-cve-des-vm-proxmox). Il lance une commande fixe de consultation via le Guest Agent et requiert les permissions propres à `exec` et `exec-status` indiquées ci-dessus.

`PVEAuditor` est un point de départ pour la consultation si ses droits couvrent les ressources prévues. Le droit d'exécution du Guest Agent permet des opérations plus larges que la commande fixe utilisée par LabPilot. L'attribuer uniquement si le collecteur Debian est nécessaire, sur le périmètre de VM retenu. [Contrôles des ressources du cluster](https://github.com/proxmox/pve-manager/blob/master/PVE/API2/Cluster.pm) · [Contrôles du Guest Agent](https://github.com/proxmox/qemu-server/blob/master/src/PVE/API2/Qemu/Agent.pm)

### 7. Stocker le secret localement

Renseigner les trois variables de la [configuration Proxmox](#proxmox) dans le fichier `.env` local.

Le secret ne doit être partagé ni dans les messages de diagnostic ni dans les captures d'écran.

Vérifier que `.env` est ignoré par Git :

```bash
git check-ignore .env
```

Si cette commande ne confirme pas que le fichier est ignoré, corriger `.gitignore` avant de poursuivre.

Ne pas ajouter le fichier `.env` à l'index Git.

---

## 🔒 Certificat TLS de Proxmox

LabPilot vérifie le certificat HTTPS du serveur Proxmox au moyen d'un certificat CA local.

Le fichier attendu par l'outil est :

```text
certs/proxmox-root-ca.pem
```

Le chemin est fixé par les appelants Python (`labpilot/agent/tools.py` et `labpilot/proxmox/proxmox_guest_agent.py`), à partir de la racine du dépôt. `PROXMOX_CA_FILE` est une constante interne. Aucune variable d'environnement ne permet de changer ce chemin.

Le certificat CA doit être obtenu depuis une source fiable, correspondant à l'autorité qui a signé le certificat du serveur Proxmox.

### Pourquoi installer le certificat CA ?

Une connexion HTTPS ne doit pas être considérée comme sûre simplement parce qu'elle utilise le port `8006`.

La vérification TLS permet de vérifier la chaîne de confiance du certificat du serveur et de détecter notamment un certificat non reconnu ou une interception.

Le transport commun `labpilot/proxmox/proxmox_http.py` crée son contexte TLS à partir du fichier CA.

Le certificat du serveur doit également correspondre au nom utilisé dans `PROXMOX_URL`.

Si l'URL utilise un nom DNS, ce nom doit être présent dans les noms couverts par le certificat. Si l'URL utilise une adresse IP, le certificat doit être valide pour cette adresse IP.

### Installer le certificat

Depuis la racine du projet :

```bash
mkdir -p certs
```

Copier le certificat CA obtenu de manière fiable vers :

```text
certs/proxmox-root-ca.pem
```

Le certificat public CA peut être versionné uniquement si cela est volontaire, sûr et adapté au projet. Pour l'installation actuelle, il reste local et est exclu du dépôt.

Ne jamais remplacer la vérification TLS par un mode qui accepte tous les certificats.

### Vérifier le fichier

```bash
test -f certs/proxmox-root-ca.pem \
  && echo "Certificat CA présent" \
  || echo "Certificat CA manquant"
```

Si le fichier est absent ou invalide, l'outil doit signaler une erreur plutôt que désactiver la validation du certificat.

---

## Outils réseau

### Disponibilité et utilisation

Les quatre outils sont enregistrés en Python et en TypeScript. Les appels
ci-dessous illustrent les noms et arguments reconnus par les catalogues.
Les identifiants sont fictifs. Les outils réseau Proxmox utilisent exclusivement
des requêtes GET de consultation. Les droits requis dépendent des routes
et des ACL, détaillées dans les sections ci-dessous.

| Outil | Exemple d’arguments | Périmètre |
| --- | --- | --- |
| `etat_reseau_local` | `{}` | Interfaces, adresses et routes de l’espace réseau du processus LabPilot. |
| `inventaire_reseau_noeud_proxmox` | `{"noeud":"pve-exemple"}` | Configuration déclarée et activité rapportée d’un nœud visible. |
| `inventaire_reseau_invite_proxmox` | `{"vmid":101}` ou `{"vmid":101,"observer":true}` | Configuration courante d’un invité visible, avec observation facultative d’un invité actif. |
| `audit_mac_proxmox` | `{}` | Doublons MAC déclarés dans les configurations courantes des invités visibles, arrêtés compris. |

Les deux outils sans paramètre refusent tout argument. Le VMID doit être
un entier strictement positif compatible avec les entiers sûrs de
JavaScript. Le booléen `observer` vaut `false` par défaut. Les outils
refusent les arguments supplémentaires.

Python collecte, normalise et valide les données métier, puis produit
les résultats et les preuves. TypeScript valide les arguments avant le
pont, orchestre les outils et projette leurs résultats pour Ollama.
Le pont transporte le résultat intégral et SQLite conserve les messages
d’origine. Ollama interprète la vue reçue. Les statuts, compteurs et
preuves restent définis par les contrats Python.

Les tests hors réseau ont validé le parcours des quatre outils avec un
pont Python réel, des sources fictives et un client Ollama simulé dans
les scénarios d’orchestration. La validation sur les équipements réels
et avec Ollama réel reste à effectuer.

### Budget de présentation des résultats réseau à Ollama

`OLLAMA_BUDGET_RESULTATS_RESEAU_OCTETS` vaut **2048 octets UTF-8** par
défaut. Une valeur explicite doit être un entier JavaScript sûr et
strictement positif, écrit en chiffres décimaux. Une valeur invalide
provoque une erreur de configuration. Le budget porte, à chaque requête,
sur la somme des contenus des messages des quatre outils réseau, y compris
les résultats anciens rechargés et les métadonnées de présentation.
Les autres outils suivent leur chemin habituel. Ce plafond en octets ne
garantit pas que le contexte complet tienne dans la fenêtre du modèle.

Les résultats reconnus sont transmis intégralement s’ils tiennent dans
le budget. Sinon, TypeScript réserve les informations essentielles de
chaque résultat, puis attribue le solde aux résultats les plus récents.
La vue réduite distingue les statuts et compteurs métier des détails
omis du contexte. Pour l’audit, les occurrences présentées sont des
références d’invité et d’interface. Une paire détaillée n’est incluse
que si ses deux références sont présentes. `evaluations_tronquees`
reste la valeur produite par Python. Un résultat historique non reconnu est signalé
sans extrapolation à partir de son contenu. La reconnaissance TypeScript
contrôle l’enveloppe, la cohérence des compteurs et des statuts, les
provenances des sections et les références utilisées par la vue. Les
détails réduits sélectionnent les champs métier affichés, sans recopier
les champs inconnus ou les sous-objets qui ne sont pas projetés.
Python reste responsable de la validation complète des adresses, de la
normalisation des données et de la construction des preuves. Si les
représentations minimales dépassent le budget, l’appel à Ollama est
refusé avec un message explicite.

SQLite conserve les messages d’outils intégraux. La projection est
reconstruite pour chaque requête et les anciens messages restent intacts.
Les détails omis ne sont pas disponibles dans le contexte transmis au
modèle. Ollama ne dispose d’aucun outil pour consulter SQLite ou demander
ces preuves par référence. Le pont Python reçoit toujours le résultat
intégral et n’impose aucun plafond à la ligne JSON de réponse.

L’orchestrateur exécute les appels d’outils reçus du modèle après validation
de leurs arguments. L’audit MAC exige un appel à `audit_mac_proxmox`.
L’orchestrateur ne vérifie pas séparément que cet appel du modèle correspond
à une autorisation explicite donnée par l’utilisateur. Une instruction
adressée au modèle ne constitue donc pas un contrôle d’autorisation.

### Contrats des outils réseau

Chaque résultat indique la cible, le statut global, les sections et des codes
de diagnostic associés à leur source. Les sections distinguent les données
déclarées des observations. Une liste vide connue indique que la source a
répondu sans élément. Une information inconnue, indisponible, non applicable
ou non demandée porte un état explicite et une valeur nulle. Le statut global
décrit la disponibilité des sections demandées. Les statuts sont
`complete`, `partielle` et `indisponible`. Chaque champ facultatif
conserve son propre état.

Une source ayant répondu peut déclarer un `nombre_rejets` sans transmettre les
lignes écartées. Le contrat valide toutes les lignes conservées, émet un
diagnostic `lignes_rejetees` par source concernée et marque le résultat partiel
lorsqu'il reste des données exploitables. Une section dont toutes les lignes
ont été rejetées est indisponible.

Les adresses qualifient leur portée et les routes leur type, y compris les
types de rejet et de poursuite de recherche (`blackhole`, `unreachable`,
`prohibit`, `throw`). Une route recensée ne prouve pas qu'un trajet est
utilisable. L'activité Proxmox distingue une interface signalée inactive
d'une information manquante ou indisponible.

Les relations déclarées entre interfaces de nœud conservent leur source et
leur état résolu ou non résolu. Le contrat invité accepte des correspondances
établies, ambiguës ou non résolues, et distingue une absence d'observation
d'une observation sans correspondance fournie. Le rapprochement utilise
uniquement une MAC admissible et unique des deux côtés.

La projection Python sélectionne les champs structurés avant leur transmission
au pont et exclut les configurations brutes, les commentaires et les messages
bruts du fournisseur. Les détails réseau peuvent être conservés dans SQLite
et transmis à une instance Ollama de confiance sur l’infrastructure privée.
La politique interdit leur transmission à un LLM externe. La configuration
accepte une URL HTTP ou HTTPS. Le code d’envoi ne contrôle pas que la
destination configurée est privée et autorisée. Vérifier ce point avant d’utiliser
des données réelles. Les données réseau réelles doivent rester hors de Git.

### Collecte du réseau local

`etat_reseau_local()` est disponible dans le module Python `labpilot.reseau.reseau_local`.
Sur Linux, il requiert le programme système `ip` d'iproute2 avec le support
JSON. Les quatre commandes utilisées lisent l'espace réseau visible par
LabPilot, avec les droits du processus :

```text
ip -j -details link show
ip -j address show
ip -j -4 route show table all
ip -j -6 route show table all
```

Le collecteur conserve les interfaces, leur MAC lorsqu'elle s'applique, leurs
états administratif et opérationnel, et les relations parent et maître
rapportées dans le même espace réseau. Il classe les bridges, bonds, VLAN et
interfaces virtuelles d'après le type de lien rapporté. Une interface Ethernet
est classée physique lorsqu'un bus matériel reconnu est signalé sans type de
lien virtuel. Un nom d'interface seul laisse son type inconnu.

Les adresses IPv4 et IPv6 valides sont conservées, avec l'index et le
`nom_interface_observe` provenant de l'instantané des adresses. L'état
`rattachement` décrit la comparaison avec l'instantané des liens :

- `confirme` signifie que l'index et le nom concordent. Cette concordance
  ne garantit pas l'identité de l'interface dans le temps.
- `absent_instantane_liens` signifie que l'index manque dans un inventaire
  de liens complet.
- `index_et_nom_incoherents` signale un même index avec des noms différents.
- `non_verifiable` signifie qu'une donnée nécessaire manque, par exemple le nom
  observé ou un lien qui peut avoir été omis d'une collecte partielle.

Les divergences signalées par `instantanes_incoherents` rendent le résultat
partiel et ne comptent pas comme des lignes rejetées.

Les routes IPv4 et IPv6 conservent leurs tables, types, métriques et sauts
lorsqu'ils sont fournis, y compris les routes de rejet. Les destinations par
défaut deviennent `0.0.0.0/0` ou `::/0`, et les destinations hôtes reçoivent
un préfixe `/32` ou `/128`. Avec ces options, iproute2 omet la table `main`
et le type `unicast`. Une métrique absente reste inconnue. Une route avec
`nhid` conserve sa `reference_nexthop` et les sauts explicitement observés.
Si la référence figure seule, `sauts: null` indique une résolution
indisponible et le diagnostic `nexthop_non_resolu` rend le résultat partiel.
Une liste `sauts: []` signifie qu'aucun saut n'est présent dans la réponse.
Aucun appel supplémentaire ne développe ces références.
L'inventaire décrit des instantanés successifs, sans déterminer la route
effective d'un flux ni la connectivité d'un équipement.

Le délai de deux secondes par commande est mesuré depuis l'instant qui
précède son lancement. Le temps restant est partagé entre la lecture de stdout
et l'attente de la fin du processus, y compris si stdout se ferme avant sa
terminaison. La création du processus par le système ne peut pas être
interrompue par ce délai. Le décodage et la normalisation se font après la
terminaison du processus.

La lecture de stdout est plafonnée à 1 Mio par commande et stderr est écarté.
En cas de dépassement ou d'erreur de lecture, LabPilot ferme le pipe, envoie
`SIGKILL` si le processus tourne encore, puis attend au plus 200 ms pour
récupérer son statut. Le noyau peut différer la terminaison d'un processus
bloqué en attente non interruptible. Cette attente de nettoyage est distincte
du délai de collecte. Sous CPython sur Linux, si le délai de nettoyage
expire, le destructeur de `Popen` tente une récupération non bloquante et
conserve le processus encore actif pour les nettoyages effectués lors des
lancements suivants. Un enfant qui termine après cette tentative peut donc
rester zombie jusqu'au prochain nettoyage ou à la sortie du parent. Les
autres sources continuent d'être traitées. Les tests simulent les quatre
commandes avec des données fictives.

### Réseau d'un nœud Proxmox

`inventaire_reseau_noeud_proxmox(noeud)` est disponible dans
`labpilot.reseau.reseau_proxmox`. Il vérifie d'abord le nom du nœud et sa présence dans
`GET /api2/json/cluster/resources`. Il consulte ensuite uniquement ce nœud via
`GET /api2/json/nodes/{node}/network`, avec le transport HTTPS Proxmox commun
et son délai de 10 secondes par requête. Un nœud absent de l'inventaire visible
ou explicitement signalé hors ligne arrête la collecte avant la seconde requête.

- `configuration` présente les noms et types déclarés, les VLAN explicitement
  renseignés, les relations port, membre et parent, ainsi que les adresses,
  préfixes et passerelles IPv4/IPv6 disponibles.
- `activite` présente l'indicateur `active` rapporté par Proxmox. Une valeur
  manquante ou nulle reste inconnue. Une erreur de collecte peut rendre la
  section indisponible. Une activité signalée ne confirme ni la connectivité
  ni l'application de la configuration déclarée.
- Une relation est résolue si son nom ou son alias identifie une seule interface
  acceptée. Une référence absente, masquée ou ambiguë reste non résolue.
  Les doublons sont écartés. Les lignes invalides sont comptées séparément
  dans les deux sections afin de préserver les données exploitables. Un alias
  syntaxiquement valide compte dans les ambiguïtés même lorsqu'un autre alias
  invalide fait rejeter la configuration de son interface.

Une adresse fournie sans préfixe exploitable est écartée et comptée dans
`lignes_rejetees` pour la section configuration. Les autres adresses valides
restent visibles. Si aucune adresse exploitable ne reste après un rejet, le
champ `adresses` est indisponible. En l'absence de données d'adresse et de
rejet, il reste inconnu. Un préfixe déjà fourni dans `cidr` ou `cidr6` est
restitué tel qu'il a été fourni par l'API.

Le statut `complete` indique que les collectes et la projection ont réussi
selon le contrat. La visibilité des interfaces dépend des ACL et certaines
relations peuvent rester non résolues.

La visibilité du nœud dépend du token et des ACL effectives. La source publique
de l'API permet à un utilisateur authentifié de demander la liste des réseaux
et filtre certains bridges selon les droits SDN, notamment `SDN.Audit` et
`SDN.Use`. Vérifier les règles de la version installée et les ressources
visibles avec le token configuré avant toute décision de changement de droits.
Aucune permission n'a été vérifiée sur un équipement réel. [API réseau Proxmox](https://github.com/proxmox/pve-manager/blob/master/PVE/API2/Network.pm)

Les champs et leur disponibilité peuvent varier selon la version. Le schéma
déclare les VLAN et `netmask6` comme entiers, mais l'implémentation du GET
peut transmettre des chaînes décimales issues de la configuration. Le
collecteur les convertit avant la validation. `vlan-id` identifie une interface
VLAN, `ovs_tag` est le tag d'un port OVS et `bridge-access` est le VLAN
d'accès d'un port de bridge. Le champ `vlan` du contrat ne peut porter
qu'un identifiant par interface. Plusieurs valeurs distinctes sont signalées
par un rejet de configuration. Le GET construit `altnames` comme une liste
de noms et `vlan-raw-device` désigne le parent VLAN sous forme textuelle.
Le parseur courant renseigne `active` avec `1` pour les interfaces relevées
avec le drapeau `IFF_UP`. Le collecteur accepte aussi les booléens et la
valeur numérique `0` lorsqu'ils sont fournis, et laisse un champ absent
inconnu. [Schéma et construction de la réponse GET](https://github.com/proxmox/pve-manager/blob/master/PVE/API2/Network.pm#L309) · [Parseur réseau Proxmox](https://github.com/proxmox/pve-common/blob/master/src/PVE/Network/Interfaces.pm)

Le collecteur ne déduit ni le type ni l'identifiant VLAN du nom de l'interface. Le transport
commun retourne uniquement `data`, ce qui ne permet pas de détecter les
changements en attente signalés ailleurs dans la réponse API. Les commentaires,
scripts et corps bruts sont exclus des résultats. L'inventaire se limite au
nœud demandé.

### Configuration réseau des invités Proxmox

`inventaire_reseau_invite_proxmox(vmid, observer=False)` est disponible dans
`labpilot.reseau.reseau_proxmox`. Il résout le type et le nœud de l'invité visible
via `GET /api2/json/cluster/resources`, puis lit la configuration de cette
seule machine, y compris si elle est arrêtée :

- QEMU utilise `GET /api2/json/nodes/{node}/qemu/{vmid}/config?current=1`.
- LXC utilise `GET /api2/json/nodes/{node}/lxc/{vmid}/config?current=1`.

`current=1` sélectionne la configuration courante selon Proxmox, sans les
changements en attente. Par défaut (`observer=False`), la section
`observation` reste `non_demande` et aucune requête d'observation n'est
émise. Les sources publiques vérifient `VM.Audit` sur `/vms/{vmid}` pour
ces deux routes. Vérifier les droits effectifs sur la version installée.
[API QEMU](https://github.com/proxmox/qemu-server/blob/master/src/PVE/API2/Qemu.pm#L1851) · [API LXC](https://github.com/proxmox/pve-container/blob/master/src/PVE/API2/LXC/Config.pm#L22)

Seules les interfaces `netN` sont traitées. Pour QEMU, le collecteur reconnaît
la notation `modèle=MAC` et la forme `model=…,macaddr=…`. Il projette la MAC,
le bridge, le tag VLAN et les trunks, dont les plages explicites sont
converties en listes d'identifiants. Pour LXC, il utilise `name`, `hwaddr`,
`bridge`, `tag`, `trunks` et `ip`/`ip6`. Les trunks LXC sont des listes
séparées par des points-virgules. Les adresses statiques doivent contenir leur
préfixe. Les modes `dhcp`, `manual` et, en IPv6, `auto` ne produisent pas
d'adresse statique. [Format QEMU](https://github.com/proxmox/qemu-server/blob/master/src/PVE/QemuServer/Network.pm#L44) · [Format LXC](https://github.com/proxmox/pve-container/blob/master/src/PVE/LXC/Config.pm#L840)

Dans les lignes de configuration, `modele` restitue le modèle QEMU déclaré
et `type_interface` le type LXC déclaré. Les champs réservés à l'autre type
d'invité sont `non_applicable`. Les passerelles sont normalisées, avec
l'IPv4 avant l'IPv6. LXC restitue ses adresses, modes et passerelles de
`netN` avec la provenance `source_configuration_ip: configuration_lxc`
lorsqu'une valeur IP est déclarée.

Pour QEMU, le collecteur associe `netN` à `ipconfigN` par leur indice
numérique uniquement, dans la même réponse de configuration. Il restitue
les valeurs déclarées `ip`, `ip6`, `gw` et `gw6` avec la provenance
`source_configuration_ip: cloud_init`. Les adresses statiques utilisent
CIDR, `dhcp` et `manual` sont acceptés par les validateurs Proxmox, et
`auto` s'applique à IPv6. Une passerelle n'est retenue qu'avec une adresse
statique valide de la même famille. Proxmox documente des valeurs de repli,
dont DHCP IPv4 lorsque Cloud-Init est activé et qu'aucune adresse n'est
déclarée. LabPilot laisse les champs manquants à `inconnu`.
[Schéma Cloud-Init QEMU](https://github.com/proxmox/qemu-server/blob/master/src/PVE/QemuServer/Network.pm#L146) · [Validateurs IP Proxmox](https://github.com/proxmox/pve-common/blob/master/src/PVE/JSONSchema.pm#L549)

Une déclaration Cloud-Init orpheline, ambiguë ou invalide est comptée dans
`lignes_rejetees`. Elle ne crée aucune interface et ne fait pas perdre les
champs valides de `netN`. Lorsqu'une famille IP est invalide, les valeurs
exploitables de l'autre famille restent disponibles.

Le collecteur reconnaît les références `user`, `meta`, `vendor` et
`network` de `cicustom`. Les trois premières, seules ou combinées sans
`network`, ne changent pas le statut réseau. Le diagnostic
`cloud_init_reseau_personnalise` indique qu'un snippet réseau peut supplanter
le réseau généré par Proxmox. Le diagnostic
`cloud_init_personnalisation_invalide` indique que la présence d'un
remplacement ne peut pas être déterminée. Ces diagnostics qualifient toute
la section configuration. Le résultat devient partiel si des interfaces
exploitables restent disponibles. La personnalisation n'augmente pas le
nombre de lignes rejetées.

Dans les deux cas, les champs `netN` et `ipconfigN` valides restent visibles
comme déclarations Proxmox. La provenance `cloud_init` identifie leur origine
et le diagnostic doit accompagner toute interprétation de ces valeurs.
Le collecteur vérifie la forme des références sans vérifier l'existence du
stockage ou des snippets. Il ne consulte et ne restitue ni les références ni
leur contenu. Les déclarations ne prouvent ni l'exécution de Cloud-Init,
ni l'application de la configuration, ni l'existence d'une interface, d'une
adresse utilisée ou d'une route active dans l'invité.
[Schéma `cicustom`](https://github.com/proxmox/qemu-server/blob/master/src/PVE/QemuServer.pm#L740) · [Générateur Cloud-Init Proxmox](https://github.com/proxmox/qemu-server/blob/master/src/PVE/QemuServer/Cloudinit.pm#L568)

Les propriétés inconnues de `netN`, les commentaires, les identifiants
Cloud-Init, les clés SSH et les configurations brutes sont exclus de la
projection. Une propriété dupliquée ou invalide dans les champs traités de
`netN` fait rejeter son interface. Les autres interfaces restent disponibles.

### Observation et corrélation des interfaces invitées

Avec `observer=True`, la collecte exploite l'état de fonctionnement fourni
par l'inventaire du cluster. Pour un invité arrêté, l'observation est
`non_applicable`. Si l'état n'établit pas que l'invité est en cours
d'exécution, l'observation est `inconnu`. Dans ces deux cas, seule la
configuration est demandée après résolution de la cible. Un changement
d'état entre les appels peut rendre l'observation indisponible.

| Type | Route en lecture | Privilège de lecture vérifié dans les sources actuelles |
| --- | --- | --- |
| QEMU | `GET /api2/json/nodes/{node}/qemu/{vmid}/agent/network-get-interfaces` | `VM.GuestAgent.Audit` sur `/vms/{vmid}` |
| LXC | `GET /api2/json/nodes/{node}/lxc/{vmid}/interfaces` | `VM.Audit` sur `/vms/{vmid}` |

QEMU suppose un agent configuré, joignable et compatible avec la commande
de consultation. Proxmox renvoie un objet `result` contenant les interfaces,
avec `name`, et éventuellement `hardware-address` et `ip-addresses` (familles
`ipv4` et `ipv6`). LXC consulte l'espace réseau du conteneur actif et
renvoie directement un tableau. LabPilot accepte le format moderne
(`hardware-address`, `ip-addresses`, familles `inet` et `inet6`) ainsi que
les champs historiques `hwaddr`, `inet` et `inet6` en notation CIDR pour les
adresses. Lorsque la liste moderne est présente, elle fait foi.
La disponibilité des routes et les droits effectifs dépendent de la version
installée. [API QEMU](https://github.com/proxmox/qemu-server/blob/master/src/PVE/API2/Qemu/Agent.pm#L76) · [Schéma QEMU Guest Agent](https://github.com/qemu/qemu/blob/master/qga/qapi-schema.json) · [API LXC](https://github.com/proxmox/pve-container/blob/master/src/PVE/API2/LXC.pm#L2996) · [Collecte LXC](https://github.com/proxmox/pve-container/blob/master/src/PVE/LXC.pm#L1215)

La section observée expose le nom, la MAC et les adresses avec leur préfixe.
La portée est renseignée pour les adresses de bouclage (`host`) et de lien
local (`link`), et reste inconnue autrement. Les interfaces internes et de
bouclage restent visibles. Les adresses invalides sont isolées et comptées
comme rejets, tout comme les interfaces invalides ou dont le nom est
dupliqué. Les deux sources sont indépendantes. Une erreur de l'une laisse
les données exploitables de l'autre disponibles. Le diagnostic HTTP reste
générique lorsque le transport ne dispose pas d'un code plus précis.
Une erreur structurée de l'agent peut produire `agent_indisponible` ou
`route_non_supportee`. Les réponses et messages bruts ne sont pas projetés.

Une correspondance est établie uniquement si la MAC normalisée est unique
dans chaque source et utilisable pour la corrélation. Les MAC nulles,
broadcast et multicast restent visibles dans les inventaires et sont
exclues de la corrélation. Les MAC unicast administrées localement restent
éligibles. Les MAC éligibles de lignes rejetées comptent aussi dans la
détection des doublons. Pour une MAC commune aux deux sources, un doublon
produit le diagnostic de section `correspondance_ambigue`, y compris si
tous ses candidats observés ont été rejetés. Une ligne de correspondance
est `ambigue` si au moins un candidat reste projeté et `non_resolue`
sinon. Lorsque l'une des sources est indisponible, aucune ligne de
corrélation n'est produite. Une différence d'adresse IP
entre configuration et observation n'est pas un diagnostic. Les diagnostics
Cloud-Init continuent à qualifier la configuration déclarée.

### Audit des doublons MAC Proxmox

L’implémentation Python est terminée. Le point d’entrée
`labpilot.reseau.audit_mac_proxmox.audit_mac_proxmox()` est disponible sans argument
et figure dans les catalogues Python et TypeScript.

#### Périmètre, routes et confidentialité

L’audit consulte en lecture seule les configurations courantes déclarées
des VM QEMU et des conteneurs LXC visibles selon les ACL, y compris les
invités arrêtés. Il effectue un seul inventaire du cluster et interroge
chaque cible retenue au plus une fois. Les routes utilisées sont les suivantes.

| Source | Route GET | Permission relevée dans les sources officielles |
| --- | --- | --- |
| Inventaire | `/api2/json/cluster/resources?type=vm` | L’API filtre les invités selon `VM.Audit` sur `/vms/{vmid}`. [Route et filtre](https://github.com/proxmox/pve-manager/blob/master/PVE/API2/Cluster.pm#L265) · [ACL de visibilité](https://github.com/proxmox/pve-manager/blob/master/PVE/API2/Cluster.pm#L586) |
| Configuration QEMU | `/api2/json/nodes/{node}/qemu/{vmid}/config?current=1` | `VM.Audit` sur `/vms/{vmid}`. [Source QEMU](https://github.com/proxmox/qemu-server/blob/master/src/PVE/API2/Qemu.pm#L1851) |
| Configuration LXC | `/api2/json/nodes/{node}/lxc/{vmid}/config?current=1` | `VM.Audit` sur `/vms/{vmid}`. [Source LXC](https://github.com/proxmox/pve-container/blob/master/src/PVE/API2/LXC/Config.pm#L22) |

La version installée et les droits effectifs sur les équipements réels
restent à vérifier. L’audit utilise le transport HTTPS Proxmox existant,
avec validation TLS et refus des redirections. Il ne modifie ni les
équipements ni leurs permissions et n’effectue aucune observation
d’interface, exécution dans un invité ou collecte de topologie L2.
Les diagnostics sont assainis. Les configurations brutes, les secrets et
les en-têtes authentifiés sont exclus du canal et du résultat. La politique
de confidentialité réseau ci-dessus s’applique aux données de l’audit.

#### Architecture, limites et arrêt

Le point d’entrée appelle une seule fois `audit_mac_collecte.py`. Un
nouvel interpréteur Python par collecte isole les lectures et réutilise
les collecteurs de configuration et la projection MAC de
`reseau_proxmox.py`. Le processus persistant valide et accumule les
événements JSON sur un canal dédié, séparé du `stdout` du pont.
`audit_mac_contrats.py` valide la couverture et construit les groupes
de doublons et les évaluations.

| Limite interne | Effet |
| --- | --- |
| 4 lectures simultanées, par lots | Une lecture lente peut retarder le lot suivant. |
| 500 configurations tentées | Les cibles au-delà du plafond restent non tentées. Aucune relance automatique. |
| 110 secondes, inventaire compris | L’horloge monotone borne la collecte. Les résultats validés restent disponibles après interruption. |
| 10 secondes réservées à l’arrêt et à la restitution | L’objectif global est de 120 secondes, avec arrêt forcé après une attente bornée si nécessaire. |
| 20 000 entrées d’inventaire | Au-delà, l’inventaire est indisponible. |
| 2 Mio par message interne | Un inventaire trop volumineux est indisponible. Un message de résultat de configuration trop volumineux côté enfant rend cette configuration indisponible. Un message hors limite reçu par le superviseur interrompt la collecte. |
| 32 Mio pour le canal interne | Le superviseur valide les messages complets encore dans le budget et conserve leurs résultats. Un message coupé à la limite ne compte pas comme résultat. |
| 200 évaluations détaillées de paires | Le plafond porte sur l’ensemble de l’audit. Toutes les occurrences admissibles des groupes et le nombre exact de paires sont conservés. |

Le canal borne les messages assainis. La lecture des corps HTTP reste
régie par le transport existant. L’arrêt local peut laisser une requête
déjà reçue en cours chez Proxmox. Si le noyau retarde la terminaison, un
unique thread attend et récupère l’enfant résiduel tant que le parent vit.
Le pont reste disponible après restitution, mais tout nouvel audit est
refusé tant que l’enfant reste actif. Chaque appel d’audit occupe
temporairement le pont Python. Le pont fournit une seule réponse JSON finale.

#### Couverture, preuves et interprétation

`recenses` vaut zéro pour un inventaire valide et vide et `null` pour
un inventaire indisponible. Un groupe d’entrées portant le même VMID
indexable compte une fois. Les formes mal typées mais indexables
participent à la détection des ambiguïtés. Seul un VMID entier correctement
typé peut servir de cible. Chaque groupe ambigu et chaque entrée sans
VMID indexable compte comme une cible non résolue.

Lorsque `recenses` est connu, il égale la somme de ces six compteurs.

| Compteur | Signification |
| --- | --- |
| `cibles_non_resolues` | Cibles invalides ou ambiguës, sans requête de configuration. |
| `completes` | Configurations exploitables sans limitation détectée. |
| `partielles` | Données exploitables malgré une limitation, par exemple des lignes rejetées, une clé non canonique écartée ou un `link_down` invalide. |
| `indisponibles` | Tentatives terminées sans configuration exploitable. |
| `non_tentees` | Cibles résolues sans annonce de début reçue. |
| `interrompues` | Tentatives annoncées sans résultat final validé. L’annonce précède l’émission effective du GET. |

Le statut `complete` décrit la couverture des configurations, y compris
un inventaire valide et vide. Une erreur annoncée après le dernier
résultat peut donc coexister avec ce statut. Le diagnostic d’exécution
reste présent et les preuves sont conservées. Le statut `partielle`
indique qu’une partie seulement des données est exploitable.
`indisponible` couvre un inventaire en échec ou un inventaire non vide
sans configuration exploitable.

- `doublon_declare` qualifie un groupe avec au moins deux occurrences
  validées sur des interfaces distinctes. Les indices supplémentaires
  issus de lignes rejetées peuvent rester dans ce groupe.
- `indice_a_confirmer` qualifie un groupe de plusieurs occurrences
  avec moins de deux déclarations validées. Un indice ne fournit aucune
  preuve de raccordement.
- `aucun_doublon_detecte` s’applique aux seules données exploitées. Une
  collecte partielle ne permet pas de conclure à l’absence de doublons
  parmi les invités non couverts. La visibilité des ACL limite aussi
  la portée d’un audit complet.

Les occurrences sont identifiées par VMID et clé `netN` canonique au sein
d’une même MAC normalisée. Les MAC nulles, broadcast et multicast sont
exclues. Les catégories `meme_invite`, `meme_noeud`, `inter_noeuds` et
`mixte_qemu_lxc` sont cumulables. Les évaluations détaillent le scénario
de fonctionnement des paires et privilégient les paires validées, puis
les paires mixtes, puis les paires d’indices. `evaluations_tronquees`
signale une limite de restitution indépendante de la couverture.

Bridge, VLAN, trunks et `link_down` décrivent le raccordement déclaré.
Un `link_down` absent reste inconnu et une valeur invalide est indisponible.
Un doublon déclaré ne prouve aucun conflit réseau. L’audit n’établit
pas de domaine L2 commun et restitue un risque `indetermine`.

#### Exemples fictifs du résultat Python

<details>
<summary>Collecte complète sans doublon</summary>

```json
{
  "statut": "complete",
  "perimetre": {"visibilite": "invites_visibles_par_acl", "configuration": "courante"},
  "couverture": {
    "recenses": 1,
    "cibles_non_resolues": 0,
    "completes": 1,
    "partielles": 0,
    "indisponibles": 0,
    "non_tentees": 0,
    "interrompues": 0
  },
  "constat": "aucun_doublon_detecte",
  "groupes": [],
  "nombre_paires": 0,
  "evaluations_tronquees": false,
  "diagnostics": []
}
```

</details>

<details>
<summary>Doublon déclaré entre deux invités</summary>

```json
{
  "statut": "complete",
  "perimetre": {"visibilite": "invites_visibles_par_acl", "configuration": "courante"},
  "couverture": {
    "recenses": 2,
    "cibles_non_resolues": 0,
    "completes": 2,
    "partielles": 0,
    "indisponibles": 0,
    "non_tentees": 0,
    "interrompues": 0
  },
  "constat": "doublons_declares_detectes",
  "groupes": [
    {
      "mac": "02:00:5e:00:53:01",
      "constat": "doublon_declare",
      "categories": ["inter_noeuds", "mixte_qemu_lxc"],
      "membres": [
        {
          "vmid": 101,
          "type": "qemu",
          "noeud": "pve-exemple-a",
          "interface": "net0",
          "qualite": "validee",
          "source": "proxmox_config_courante",
          "etat": {"etat": "connu", "valeur": "actif"},
          "bridge": {"etat": "connu", "valeur": "vmbr-exemple"},
          "vlan": {"etat": "connu", "valeur": 20},
          "trunks": {"etat": "connu", "valeur": []},
          "link_down": {"etat": "connu", "valeur": false}
        },
        {
          "vmid": 102,
          "type": "lxc",
          "noeud": "pve-exemple-b",
          "interface": "net0",
          "qualite": "validee",
          "source": "proxmox_config_courante",
          "etat": {"etat": "connu", "valeur": "arrete"},
          "bridge": {"etat": "connu", "valeur": "vmbr-exemple"},
          "vlan": {"etat": "connu", "valeur": 20},
          "trunks": {"etat": "connu", "valeur": []},
          "link_down": {"etat": "connu", "valeur": false}
        }
      ],
      "nombre_paires": 1,
      "evaluations": [
        {
          "paire": [0, 1],
          "constat": "doublon_declare",
          "scenario": "actif_arrete",
          "risque": "indetermine",
          "preuves": ["mac_declaree_identique"],
          "limitations": ["domaine_l2_non_etabli", "aucune_observation_reseau"]
        }
      ],
      "evaluations_tronquees": false
    }
  ],
  "nombre_paires": 1,
  "evaluations_tronquees": false,
  "diagnostics": []
}
```

</details>

<details>
<summary>Collecte partielle avec indice à confirmer</summary>

```json
{
  "statut": "partielle",
  "perimetre": {"visibilite": "invites_visibles_par_acl", "configuration": "courante"},
  "couverture": {
    "recenses": 2,
    "cibles_non_resolues": 0,
    "completes": 1,
    "partielles": 1,
    "indisponibles": 0,
    "non_tentees": 0,
    "interrompues": 0
  },
  "constat": "indices_a_confirmer",
  "groupes": [
    {
      "mac": "02:00:5e:00:53:01",
      "constat": "indice_a_confirmer",
      "categories": ["inter_noeuds", "mixte_qemu_lxc"],
      "membres": [
        {
          "vmid": 101,
          "type": "qemu",
          "noeud": "pve-exemple-a",
          "interface": "net0",
          "qualite": "validee",
          "source": "proxmox_config_courante",
          "etat": {"etat": "connu", "valeur": "actif"},
          "bridge": {"etat": "connu", "valeur": "vmbr-exemple"},
          "vlan": {"etat": "connu", "valeur": 20},
          "trunks": {"etat": "connu", "valeur": []},
          "link_down": {"etat": "connu", "valeur": false}
        },
        {
          "vmid": 102,
          "type": "lxc",
          "noeud": "pve-exemple-b",
          "interface": "net0",
          "qualite": "indice_ligne_rejetee",
          "source": "proxmox_config_courante",
          "etat": {"etat": "connu", "valeur": "arrete"},
          "bridge": {"etat": "inconnu", "valeur": null},
          "vlan": {"etat": "inconnu", "valeur": null},
          "trunks": {"etat": "inconnu", "valeur": null},
          "link_down": {"etat": "inconnu", "valeur": null}
        }
      ],
      "nombre_paires": 1,
      "evaluations": [
        {
          "paire": [0, 1],
          "constat": "indice_a_confirmer",
          "scenario": "actif_arrete",
          "risque": "indetermine",
          "preuves": ["mac_identique_avec_indice"],
          "limitations": ["domaine_l2_non_etabli", "aucune_observation_reseau"]
        }
      ],
      "evaluations_tronquees": false
    }
  ],
  "nombre_paires": 1,
  "evaluations_tronquees": false,
  "diagnostics": [{"source": "configuration_courante", "code": "lignes_rejetees", "vmid": 102, "nombre": 1}]
}
```

</details>

<details>
<summary>Interruption avec conservation d’un doublon</summary>

```json
{
  "statut": "partielle",
  "perimetre": {"visibilite": "invites_visibles_par_acl", "configuration": "courante"},
  "couverture": {
    "recenses": 4,
    "cibles_non_resolues": 0,
    "completes": 2,
    "partielles": 0,
    "indisponibles": 0,
    "non_tentees": 1,
    "interrompues": 1
  },
  "constat": "doublons_declares_detectes",
  "groupes": [
    {
      "mac": "02:00:5e:00:53:01",
      "constat": "doublon_declare",
      "categories": ["inter_noeuds", "mixte_qemu_lxc"],
      "membres": [
        {
          "vmid": 101,
          "type": "qemu",
          "noeud": "pve-exemple-a",
          "interface": "net0",
          "qualite": "validee",
          "source": "proxmox_config_courante",
          "etat": {"etat": "connu", "valeur": "actif"},
          "bridge": {"etat": "connu", "valeur": "vmbr-exemple"},
          "vlan": {"etat": "connu", "valeur": 20},
          "trunks": {"etat": "connu", "valeur": []},
          "link_down": {"etat": "connu", "valeur": false}
        },
        {
          "vmid": 102,
          "type": "lxc",
          "noeud": "pve-exemple-b",
          "interface": "net0",
          "qualite": "validee",
          "source": "proxmox_config_courante",
          "etat": {"etat": "connu", "valeur": "arrete"},
          "bridge": {"etat": "connu", "valeur": "vmbr-exemple"},
          "vlan": {"etat": "connu", "valeur": 20},
          "trunks": {"etat": "connu", "valeur": []},
          "link_down": {"etat": "connu", "valeur": false}
        }
      ],
      "nombre_paires": 1,
      "evaluations": [
        {
          "paire": [0, 1],
          "constat": "doublon_declare",
          "scenario": "actif_arrete",
          "risque": "indetermine",
          "preuves": ["mac_declaree_identique"],
          "limitations": ["domaine_l2_non_etabli", "aucune_observation_reseau"]
        }
      ],
      "evaluations_tronquees": false
    }
  ],
  "nombre_paires": 1,
  "evaluations_tronquees": false,
  "diagnostics": [{"source": "audit", "code": "budget_temps_atteint"}]
}
```

</details>

<details>
<summary>Couverture complète avec erreur d’exécution</summary>

```json
{
  "statut": "complete",
  "perimetre": {"visibilite": "invites_visibles_par_acl", "configuration": "courante"},
  "couverture": {
    "recenses": 2,
    "cibles_non_resolues": 0,
    "completes": 2,
    "partielles": 0,
    "indisponibles": 0,
    "non_tentees": 0,
    "interrompues": 0
  },
  "constat": "doublons_declares_detectes",
  "groupes": [
    {
      "mac": "02:00:5e:00:53:01",
      "constat": "doublon_declare",
      "categories": ["inter_noeuds", "mixte_qemu_lxc"],
      "membres": [
        {
          "vmid": 101,
          "type": "qemu",
          "noeud": "pve-exemple-a",
          "interface": "net0",
          "qualite": "validee",
          "source": "proxmox_config_courante",
          "etat": {"etat": "connu", "valeur": "actif"},
          "bridge": {"etat": "connu", "valeur": "vmbr-exemple"},
          "vlan": {"etat": "connu", "valeur": 20},
          "trunks": {"etat": "connu", "valeur": []},
          "link_down": {"etat": "connu", "valeur": false}
        },
        {
          "vmid": 102,
          "type": "lxc",
          "noeud": "pve-exemple-b",
          "interface": "net0",
          "qualite": "validee",
          "source": "proxmox_config_courante",
          "etat": {"etat": "connu", "valeur": "arrete"},
          "bridge": {"etat": "connu", "valeur": "vmbr-exemple"},
          "vlan": {"etat": "connu", "valeur": 20},
          "trunks": {"etat": "connu", "valeur": []},
          "link_down": {"etat": "connu", "valeur": false}
        }
      ],
      "nombre_paires": 1,
      "evaluations": [
        {
          "paire": [0, 1],
          "constat": "doublon_declare",
          "scenario": "actif_arrete",
          "risque": "indetermine",
          "preuves": ["mac_declaree_identique"],
          "limitations": ["domaine_l2_non_etabli", "aucune_observation_reseau"]
        }
      ],
      "evaluations_tronquees": false
    }
  ],
  "nombre_paires": 1,
  "evaluations_tronquees": false,
  "diagnostics": [{"source": "audit", "code": "collecte_interrompue"}]
}
```

</details>

### Limites d’exploitation

- Le pont Python accepte un seul appel à la fois et rejette immédiatement
  les appels concurrents. TypeScript ne fixe ni délai par appel ni plafond
  pour la taille d’une ligne JSON. Le budget de projection s’applique après
  réception du résultat intégral.
- L’arrêt brutal du pont peut perdre les résultats encore en mémoire.
  Le redémarrage n’est pas automatique et l’arrêt immédiat d’un enfant
  d’audit n’est pas garanti si le pont disparaît brutalement.
- La limite de dix cycles d’orchestration ne plafonne pas le nombre total
  d’outils exécutés dans un échange. Plusieurs appels peuvent être proposés
  dans un même cycle.
- LabPilot ne configure pas explicitement `num_ctx` et ne gère pas la taille
  globale de l’historique Ollama. Une conversation volumineuse peut épuiser
  le budget des représentations minimales, même en mode réduit.

La maîtrise des appels, du cycle de vie du pont et de la fenêtre globale de
contexte relève des phases ultérieures.

---

## Budget global du stockage local

Chaque appel Python à `etat_stockage_local()` crée un budget indépendant de
**18 secondes et 8 Mio**. Les blocs, les montages, les mesures des systèmes de
fichiers, LVM puis ZFS se partagent ce budget dans cet ordre. Aucune famille
ne dispose d'un quota garanti. L’appel isolé à `etat_blocs_locaux()` reste
hors de cet assemblage.

### Décompte et limites

- L’échéance est absolue et repose sur une horloge monotone. Une fenêtre
  locale peut la raccourcir. Une commande dispose au maximum de 2 s de travail
  et doit laisser 0,2 s pour le nettoyage. Les mesures de systèmes de fichiers
  disposent ensemble de 3 s, avec au plus 12 sondes de 0,5 s chacune.
- Les lectures de sortie standard et d’erreur partagent le même compteur.
  Les octets lus restent débités même si le rapport est rejeté. Le plafond
  unitaire est de 1 Mio par processus, réduit à 4 Kio pour une sonde
  `fstatvfs`. L’octet de détection d’un dépassement compte aussi. Si le
  dernier octet disponible est lu avant de constater la fin du flux, le
  rapport est rejeté car son intégralité reste incertaine.
- Le contrôle est coopératif. Un appel système bloquant, le nettoyage et
  l’assemblage final peuvent porter la durée totale au-delà de 18 s.
  Les 8 Mio ne plafonnent ni la mémoire utilisée ni la taille du JSON final.
- **SMART reste en simulation uniquement.** L’entrée publique ne le demande
  pas et omet `couverture_smart`. Le parcours interne exige une simulation
  autorisée avec des fournisseurs injectés. Sa fenêtre de 4 s reste bornée
  par l’échéance commune. Les lectures passives simulées et les sorties
  simulées des commandes utilisent le même solde d’octets.

### Lecture du résultat

| Diagnostic | Signification |
|---|---|
| `budget_global_temps_epuise` | L’échéance globale de travail est atteinte ou le temps restant ne suffit plus à la sonde. |
| `budget_global_volume_epuise` | Le solde commun ne permet plus la lecture requise. |
| `reserve_nettoyage_insuffisante` | La réserve de nettoyage ne laisse plus de temps de travail. |
| `mesure_budget_epuise` | Une mesure précise a été refusée. Une cause globale éventuelle figure aussi sur la section. |
| `smart_budget_collecte` | Le budget a limité la collecte SMART simulée ou empêché de retenir un résultat. Les causes globales éventuelles figurent sur la section `blocs`. |
| `acquisition_interdite` / `violation_fournisseur_smart` | Une violation bloque toute nouvelle acquisition pour cet appel. Le volume acquis peut être inconnu. |

Une cause globale identique apparaît une seule fois par section concernée.
En cas de violation tardive sans diagnostic préalable de violation, le
rattachement à `zfs_vdevs` ou, en simulation SMART, à `blocs` est une
convention. Il ne prouve pas l’origine de la violation.

Les observations validées restent disponibles. Par exemple, si le budget
expire après les blocs, la collecte est `partielle` et les sections suivantes
sont `indisponible`. Sans section demandée connue parmi les sections
applicables, le statut est `indisponible`. Une expiration après la dernière
acquisition validée ne dégrade pas à elle seule une collecte `complete`.

---

## Stockages Proxmox visibles par le compte

Les fonctions Python de [`labpilot.stockage.proxmox`](labpilot/stockage/proxmox/)
restent hors catalogue. La section `stockages` suit le contrat commun. Une
couverture complète porte uniquement sur la vue autorisée du compte.

- `inventaire_stockage_proxmox()` lit [GET /storage](https://github.com/proxmox/pve-storage/blob/master/src/PVE/API2/Storage/Config.pm).
  Sans option `disable` ou `shared`, la configuration est respectivement
  activée ou non marquée partagée. Une liste de nœuds vide indique l’absence
  de restriction. Une liste de contenus vide correspond à `content=none`.
  Le type reste celui du fournisseur, sans déduction de capacités.
- `etat_stockage_noeud_proxmox(noeud)` vérifie le nœud dans
  [GET /nodes](https://github.com/proxmox/pve-manager/blob/master/PVE/API2/Nodes.pm)
  puis lit [GET /nodes/{node}/storage](https://github.com/proxmox/pve-storage/blob/master/src/PVE/API2/Storage/Status.pm)
  uniquement s’il est visible et en ligne. L’activation dépend aussi des
  restrictions par nœud. Les capacités sont non applicables si le stockage
  est désactivé et indisponibles s’il est inaccessible. Seules les mesures
  actives peuvent produire un zéro en octets, sérialisé sous forme de chaîne.

Les identifiants en double dans une réponse sont écartés. Les vues de nœuds
peuvent décrire le même stockage partagé. Aucun total de cluster n’est calculé.
Les diagnostics distinguent champ absent, nul, invalide et capacités incohérentes.
Si l’activité est inconnue, la disponibilité et les capacités restent inconnues.
Le contrôle de somme concerne uniquement `dir`, `lvm`, `lvmthin`, `zfspool`,
`zfs` et `rbd`. Seuls les compteurs impliqués dans une contradiction sont
écartés. Pour les autres plugins, chaque compteur est validé séparément.
Les plafonds LabPilot de 256 nœuds et 1 024 stockages par réponse s’appliquent
après décodage JSON. Le transport conserve son délai de 10 s par opération
réseau, sans plafond global de durée ni de taille de la réponse HTTP.

**Limite de la lecture seule** — Le client envoie uniquement des GET. Côté
Proxmox, [`storage_info`](https://github.com/proxmox/pve-storage/blob/master/src/PVE/Storage.pm)
peut appeler `activate_storage` avec `status_only` avant la mesure. Les effets
du plugin côté serveur ne sont pas garantis. Validation sur réponses simulées.

### Stockage déclaré des VM et conteneurs

`inventaire_stockage_invite_proxmox(vmid)` accepte un entier de 100 à 999 999 999.
Avec `VM.Audit` sur `/vms/{vmid}`, le client lit [les invités visibles](https://github.com/proxmox/pve-manager/blob/master/PVE/API2/Cluster.pm#L586)
par `GET /cluster/resources?type=vm`. Pour une cible unique, il lit ensuite
`GET /nodes/{node}/{type}/{vmid}/config?current=1` pour [QEMU](https://github.com/proxmox/qemu-server/blob/master/src/PVE/API2/Qemu.pm#L1851)
ou [LXC](https://github.com/proxmox/pve-container/blob/master/src/PVE/API2/LXC/Config.pm#L22).
Ces deux lectures ne sont pas atomiques. Aucun appel de statut du stockage,
au Guest Agent ou au système de fichiers de l’invité n’est effectué.

La section `volumes` identifie chaque emplacement par sa clé de configuration.
`type_ressource` décrit la source et `etat_natif` son rôle. La relation
`stockage_declare` expose uniquement l’identifiant du stockage, sans vérifier
son existence. Les chemins et noms de volumes ne sont pas publiés.
Plusieurs emplacements peuvent désigner le même volume. Aucun total n’est calculé.

Les chemins sous `/dev/` et la source QEMU `cdrom` sont des
`peripherique_declare` sans garantie de support physique. Les propriétés
comme `scsihw` et `virtiofs0` ne sont pas des disques. L’alias QEMU `cdrom`
désigne l’emplacement `ide2`. Sans option `media`, un disque ordinaire suit
le défaut QEMU `disk`. Un média invalide, dupliqué ou contradictoire rend
le rôle incertain lorsqu’il dépend du média. Le stockage déclaré reste
visible et aucune provision incertaine n’est publiée.

Seul `size` peut fournir `capacite_provisionnee_octets`, sérialisée en chaîne
décimale. Les unités K, M, G, T et leurs formes KiB à TiB sont binaires.
Une taille manquante, hors limites ou fractionnaire en octets reste inconnue.
La provision est non applicable aux périphériques, montages bind, ISO et
lecteurs optiques. Aucune occupation ni capacité physique n’est estimée.

Après décodage JSON, LabPilot accepte au plus 10 000 invités, 1 024 clés
de configuration et 8 192 caractères par déclaration de volume. Une ligne
rejetée conserve les autres observations. Les limites HTTP ci-dessus restent applicables.

---

### Tâches de sauvegarde Proxmox VE

`labpilot.stockage.proxmox.inventaire_taches_sauvegarde_proxmox()` effectue
un seul [GET /api2/json/cluster/backup](https://github.com/proxmox/pve-manager/blob/master/PVE/API2/Backup.pm#L112-L222).
Le compte et son jeton doivent disposer du privilège effectif `Sys.Audit` sur `/`.
Le [contrôle manuel Proxmox](tests-env/README.md) vérifie l’authentification
sur la route de version et ne garantit pas ce privilège.

La section `taches` présente les [options vzdump déclarées](https://github.com/proxmox/pve-guest-common/blob/master/src/PVE/VZDump/Common.pm),
la sélection et les règles de rétention. Les options absentes restent inconnues
avec un diagnostic informatif `champ_absent`. Les valeurs nulles, invalides
ou non reconnues limitent la couverture. La planification est filtrée par
forme, sans interprétation locale du calendrier. La prochaine échéance en
secondes Unix est celle fournie par Proxmox, même pour une tâche désactivée.
Une sélection ne prouve ni l’exécution ni l’existence d’une sauvegarde.

Après décodage HTTP, LabPilot accepte au plus 256 tâches, 4 096 VMID par
liste et 128 caractères par expression de calendrier. Aucun inventaire des
invités ou des archives n’est déclenché. Fonction Python hors catalogue.

### Inventaire des sauvegardes visibles depuis Proxmox VE

`labpilot.stockage.proxmox.inventaire_sauvegardes_proxmox()` est hors catalogue.
Par défaut, deux GET au maximum découvrent les stockages et les nœuds
(`/storage`, `/nodes`). La section `destinations` regroupe par stockage les
consultations et les motifs de non-consultation par nœud. La section
`sauvegardes` reste indisponible sans lecture réussie du contenu.

**Autorisation explicite requise.** Seul `autoriser_activation_stockage=True`
permet le [GET de contenu](https://github.com/proxmox/pve-storage/blob/master/src/PVE/API2/Storage/Content.pm#L20-L187)
`/api2/json/nodes/{node}/storage/{storage}/content?content=backup`.
[Proxmox peut activer le stockage](https://github.com/proxmox/pve-storage/blob/master/src/PVE/Storage.pm#L1288-L1372),
monter un partage, créer des répertoires ou contacter PBS. LabPilot utilise
uniquement le transport HTTPS de PVE et ne se connecte jamais directement à PBS.

La route exige `Datastore.Audit` ou `Datastore.AllocateSpace` sur
`/storage/{storage}`. Le [filtrage par volume](https://github.com/proxmox/pve-storage/blob/master/src/PVE/Storage.pm#L636-L681)
peut ensuite masquer silencieusement des archives. Pour une sauvegarde avec
propriétaire, il vérifie normalement `Datastore.AllocateSpace` sur ce stockage
et `VM.Backup` sur `/vms/{vmid}`. Le privilège plus large `Datastore.Allocate`
dispense de ce second contrôle. Aucune permission n’est modifiée.
**Une liste vide signifie uniquement qu’aucune archive n’est visible dans la
réponse.** Toute couverture est limitée à la visibilité du compte.

Les stockages locaux sont interrogés par nœud éligible. Un stockage partagé
confirmé est consulté une fois, avec un seul repli possible après une erreur
de connexion ou un délai dépassé. Les empreintes SHA-256 ont une portée
limitée au cluster configuré. Le libellé fixe `cluster_proxmox` est commun
à toutes les installations. Deux clusters peuvent donc produire les mêmes
identifiants pour un même stockage et, pour les archives, un même `volid`
et un même nœud (nœud omis si le partage est confirmé). Ne pas rapprocher
les inventaires de clusters différents sur ce seul critère.
Les alias restent distincts. Les références brutes, chemins, notes, UPID et empreintes de
chiffrement sont exclus. Les tailles rapportées et approximatives sont des
chaînes décimales en octets, sans somme ni estimation d’occupation physique.
Si les deux tailles sont présentes, chacune est validée indépendamment.
Une [taille PBS de 1 octet](https://github.com/proxmox/pve-storage/blob/master/src/PVE/Storage/PBSPlugin.pm#L715-L763)
reste inconnue car cette valeur peut remplacer une taille absente.

Limites par inventaire, sans pagination serveur :

- 256 nœuds, 1 024 stockages, 32 GET de contenu, échecs et replis compris.
- 2 000 lignes par destination interrogée, 10 000 au total, rejets compris.
  Seules les lignes examinées participent à la déduplication et au décompte
  des rejets. En cas de troncature, l’unicité sur la réponse entière reste
  inconnue. Les `volid` sont limités à 1 024 caractères.
- 8 Mio par réponse et 32 Mio cumulés de corps HTTP lus avant décodage,
  y compris les lectures rejetées. À la limite exacte sans longueur annoncée,
  la réponse est refusée par précaution.
- 10 s maximum par opération réseau et budget coopératif de 60 s sur horloge
  monotone. Les contrôles entre opérations ne garantissent pas l’interruption
  d’un appel bloquant à l’échéance. Les observations déjà obtenues sont conservées.

### Invités Proxmox VE visibles pour l’analyse des sauvegardes

`labpilot.stockage.proxmox.inventaire_invites_sauvegardes_proxmox()` effectue
un seul `GET /api2/json/cluster/resources?type=vm` via le transport HTTPS existant.
Il conserve les VM QEMU et CT LXC démarrés ou arrêtés, sans interroger les stockages.
Le [filtrage Proxmox](https://github.com/proxmox/pve-manager/blob/master/PVE/API2/Cluster.pm#L558-L603)
limite la visibilité aux invités accessibles avec `VM.Audit` sur `/vms/{vmid}`.
Sans `Pool.Audit` sur `/pool/{pool}`, l’appartenance peut être masquée.
Un pool absent est signalé sans dégrader à lui seul la couverture des invités.
Il ne permet jamais de conclure que l’invité est hors pool.

Les listes `machines`, `templates` et `indetermines` sont triées par VMID.
Chaque entrée contient le VMID, le type et quatre observations (nœud, état,
indicateur de modèle et pool) qualifiées par `connu`, `absent`, `invalide` ou
`non_demontre` (état Proxmox `unknown`). Malgré le [défaut du schéma](https://github.com/proxmox/pve-manager/blob/master/PVE/API2/Cluster.pm#L473-L479),
[des statistiques manquantes](https://github.com/proxmox/pve-manager/blob/master/PVE/API2Tools.pm#L77-L96)
peuvent laisser `template` absent. Un indicateur absent ou invalide laisse la
classification indéterminée.

Le résultat précise la provenance, la couverture, les diagnostics et les nombres
d’observations examinées et rejetées. Une collecte complète, même vide, décrit
uniquement la réponse visible par le compte. Les listes valent `null` si la
collecte est indisponible ou si toutes les lignes ont été rejetées.
Le budget indépendant limite le corps à 8 Mio avant décodage, avec un délai
réseau de 10 secondes contrôlé aux points de vérification du transport.
Seules les 10 000 premières lignes sont examinées. Toute troncature est signalée.
Sur ce périmètre, les doublons normalisés identiques comptent une seule fois
et les identités ambiguës ou contradictoires sont écartées. Le VMID reste
local au cluster configuré et à cet instant, sans garantie de continuité historique.

La provenance contient `debut_collecte_utc` avant construction du transport et
`fin_collecte_utc` après normalisation, y compris en cas d’erreur. Ces instants
UTC sont au format ISO 8601 avec six décimales et le suffixe `Z`. Si la fin
précède le début, les deux valeurs sont conservées et le diagnostic
`recul_horloge` signale un intervalle inutilisable pour comparer les collectes.
La collecte devient partielle si elle était complète. Le budget réseau repose
sur l’horloge monotone indépendante.

Avant restitution, un contrôle local vérifie les champs autorisés, les types,
les horodatages, l’unicité et la classification des invités, les compteurs et
la cohérence des diagnostics avec la couverture. Une incohérence interne lève
une `RuntimeError` sans données brutes. Les erreurs de collecte Proxmox restent
des résultats structurés avec diagnostics.

### Historique des exécutions de sauvegarde Proxmox VE

`labpilot.stockage.proxmox.historique_sauvegardes_proxmox(since, until)`
exige deux secondes Unix entières, positives ou nulles, inférieures à 2⁵³,
avec `since <= until`. La fenêtre fixe porte sur le **début** des exécutions,
bornes incluses. Une fin peut dépasser la fenêtre.

Après un GET de découverte sur `/api2/json/nodes`, le collecteur lit uniquement
`GET /api2/json/nodes/{node}/tasks` avec `typefilter=vzdump`, `source=all`,
`since`, `until`, `start` et `limit=100`. Aucun filtre par VMID ou erreur,
aucune lecture des journaux. Selon la [liste des tâches PVE](https://github.com/proxmox/pve-manager/blob/master/PVE/API2/Tasks.pm#L35-L245),
`Sys.Audit` sur `/nodes/{node}` donne accès aux tâches des autres utilisateurs.
Sans ce privilège, un jeton voit ses propres tâches et un utilisateur voit
les siennes et celles de ses jetons. La rétention des index PVE limite aussi
les résultats. Une liste vide ne prouve aucune absence réelle d’exécution.

| Portée | Limites |
| --- | --- |
| Découverte séparée | 1 GET, 8 Mio, 10 s, 256 premières entrées |
| Historique | 32 GET, 3 200 observations, 8 Mio par réponse et 32 Mio cumulés |
| Nœud en ligne | 5 pages de 100 observations au maximum |
| Ensemble | 60 s coopératives, découverte comprise, 10 s par opération réseau |

Les nœuds sont consultés par ordre alphabétique, une page par tour. Seule
une page courte confirme la fin visible. Une page pleine sans possibilité
de poursuivre limite la couverture. Les décalages de pagination peuvent
produire des doublons ou des omissions si les index changent pendant la lecture.
La déduplication porte sur les lignes examinées. L’identité est un SHA-256 de
l’UPID contextualisé par le nœud et le libellé de cluster configuré, sans
garantie d’unicité entre installations. Les observations contradictoires
d’une même identité sont écartées.

Le résultat fournit la fenêtre, les instants UTC, la couverture globale et par
nœud, les compteurs, les diagnostics et les limites. Un recul d’horloge est
signalé. Le champ `exploitabilite` décrit les pages reçues globalement et
pour chaque nœud. La colonne `executions` concerne le résultat global.

| `exploitabilite` | Observations | `executions` |
| --- | --- | --- |
| `aucune_page` | Aucune page valide reçue | `null` |
| `vide` | Au moins une page valide, aucune ligne examinée | `[]` |
| `tout_rejete` | Des lignes examinées, toutes rejetées | `null` |
| `exploitable` | Au moins une exécution retenue | Liste non vide |

Un rejet intégral rend la couverture inconnue, même si un autre nœud a
renvoyé une page vide. Les observations valides restent disponibles en cas
d’erreur partielle. Un contrat interne incohérent lève une `RuntimeError`.

Chaque exécution conserve l’identité pseudonymisée, le nœud, le type, un
VMID candidat éventuel, le début, la fin éventuelle et le résultat.
Les [statuts PVE](https://github.com/proxmox/pve-common/blob/master/src/PVE/UPID.pm#L64-L98)
sont normalisés en `succes`, `avertissement`, `echec`, `en_cours` ou
`indeterminee`. Le champ `motif` vaut `null` pour les quatre premiers résultats.
Pour une exécution indéterminée, il distingue un statut inconnu, une erreur
de lecture du statut, un avertissement mal formé, une fin invalide ou une
contradiction entre statut et fin. Par prudence, LabPilot écarte des échecs
les erreurs de lecture et les formes invalides du marqueur `WARNINGS`.
Proxmox transmet aussi des erreurs terminales en texte libre sans préfixe
obligatoire. Ce texte est classé en échec avec une fin valide et jamais restitué.
Un échec groupé ne démontre aucun échec individuel. Ni le VMID candidat ni
l’horaire ne prouvent un lien avec une tâche programmée ou une archive.

### Analyse déterministe des sauvegardes Proxmox VE

`labpilot.stockage.proxmox.analyser_sauvegardes_proxmox(invites, taches, archives, historique, reference_utc, seuil_max_secondes=None)`
reçoit les quatre résultats publics déjà collectés et un `datetime` explicite
avec décalage UTC nul. Le moteur valide les contrats avant analyse et lève
`ValueError` si une entrée est incompatible. Il ne consulte ni réseau, ni
disque, ni horloge, ni LLM. L’appelant doit garantir le même environnement
pour les quatre entrées. Le libellé de cluster commun ne distingue pas deux
installations et les instantanés ne sont pas nécessairement simultanés.

Les VM et CT, y compris arrêtés, figurent dans `machines`. Les listes
`templates` et `indetermines` restent séparées. Chaque machine distingue
trois dimensions indépendantes.

- **Couverture programmée.** Une tâche activée dont la sélection et la portée
  correspondent suffit pour `couverte` si le collecteur qualifie sa planification
  de connue. Une tâche potentiellement applicable sans planification exploitable
  reste incertaine, même si une prochaine échéance est renseignée. Une autre
  tâche peut établir la couverture. Le moteur respecte les listes,
  exclusions et pools, sans interpréter le calendrier. Une restriction de
  [nœud absente](https://github.com/proxmox/pve-manager/blob/master/PVE/Jobs.pm#L289-L299)
  autorise tous les nœuds. Un pool masqué ou une activation inconnue peut
  laisser la décision `indeterminee`. Seul un inventaire complet sans tâche
  applicable ni correspondance incertaine permet `sans_tache_identifiee`.
- **Archives et ancienneté.** Une correspondance type et VMID donne `visible`
  à titre candidat. La réutilisation du VMID reste possible. Sans correspondance,
  `aucune_visible` exige une collecte complète sans identité incomplète
  compatible. Sinon la présence est `indeterminee`. L’âge affiché en secondes
  entières porte sur la date valide la plus récente, même en collecte partielle.
  Les ex æquo sont comptés ensemble. Les dates absentes ou invalides sont
  comptées comme inconnues, les dates futures séparément. Ces incertitudes
  empêchent d’établir la dernière date. `seuil_depasse` reste alors `null`,
  comme en l’absence de seuil. Le dépassement est strict, comparé avant
  arrondi à un seuil entier en secondes de 0 à 2⁵³ − 1.
- **Exécutions.** Le VMID fournit uniquement des `executions_candidates`.
  Les résultats et motifs restent distincts. Les exécutions groupées ou sans
  machine correspondante restent dans `historique.non_attribuables`. Les
  listes valent `null` pour `aucune_page` et `tout_rejete`. Une date commune
  ne démontre aucun lien entre tâche, archive et exécution.

Les conclusions restent limitées aux données visibles. Chaque liste de preuves
de tâches ou d’archives fournit au plus huit identifiants avec le nombre total.
Chaque exécution figure une seule fois, dans la limite des 3 200 observations
de l’historique.

### Supervision des sauvegardes Proxmox VE

La fonction Python `labpilot.stockage.proxmox.superviser_sauvegardes_proxmox(since, until, *, seuil_max_secondes=None, autoriser_activation_stockage=False)`
valide la fenêtre Unix inclusive, le seuil facultatif et l’autorisation avant
toute requête. Elle appelle successivement les collecteurs d’invités, de tâches,
d’archives et d’historique, chacun avec ses limites propres. Le moteur reçoit
l’instant UTC relevé après la dernière collecte. La fenêtre porte uniquement
sur l’historique. Les quatre collectes ne sont pas simultanées.

**Par défaut, aucun contenu de stockage n’est interrogé.** La découverte des
destinations reste possible. Seul un accord explicite passé par
`autoriser_activation_stockage=True` permet les GET de contenu susceptibles
d’activer des stockages. La présence d’archives reste indéterminée sans
contenu exploitable. Les autres résultats restent disponibles.

Le champ `statut` décrit la qualité des quatre collectes. Il vaut `complete`
si toutes sont complètes, `indisponible` si toutes sont indisponibles et
`partielle` dans les autres cas. Les diagnostics et limites de chaque source
restent dans `collectes`. Le détail du moteur est conservé dans `analyse`.

Chaque groupe de `synthese` indique son `denominateur`. Une population
indisponible donne des compteurs `null`, une population visible vide donne
des zéros. Les compteurs portent sur les observations retenues.

| Groupe | Population comptée |
| --- | --- |
| `invites` | Machines ordinaires, modèles et classifications indéterminées |
| `couverture_programmee`, `presence_archive`, `anciennete` | Toutes les machines ordinaires, y compris les décisions indéterminées. Sans seuil, la comparaison est `non_demande` |
| `archives` | Toutes les archives visibles, dont le sous-ensemble sans machine candidate |
| `executions` | Toutes les exécutions visibles dans la fenêtre, y compris les exécutions groupées et indéterminées |

`archives_non_attribuees` conserve les archives sans correspondance type et
VMID sur l’inventaire complet des machines ordinaires. Le plafonnement des
preuves affichées ne change pas cette liste. Les exécutions sans candidat
restent séparées dans `analyse.historique.non_attribuables`. Une incohérence
interne détectée au contrôle de sortie lève une `RuntimeError`.

### Transport HTTPS Proxmox Backup Server

`labpilot.stockage.pbs.TransportPBS` est indépendant du client Proxmox VE.
Il n’effectue aucune requête à l’import ou à la construction. Seul l’appel
explicite à `lire_donnees("/api2/json/version")` est autorisé à ce stade.
Cette [route de version PBS](https://github.com/proxmox/proxmox-backup/blob/master/src/api2/version.rs)
ne qualifie pas les droits sur les sauvegardes. Aucun collecteur PBS ni outil
du catalogue ne l’appelle.

Le constructeur reçoit uniquement des arguments nommés. L’appelant fournit
`identite` (libellé stable propre au serveur), `url` (origine HTTPS seule,
port 8007 par défaut), `token_id` et `token_secret`. L’identité publique
`identite_serveur` est une empreinte SHA-256 du libellé, de l’hôte normalisé
et du port. Une rotation de jeton la conserve. Un changement d’adresse ou
de libellé la modifie. Il appartient à l’appelant de distinguer deux serveurs
successifs à la même adresse.

Réserver les secrets réels au fichier `.env` protégé hors environnement Codex.
Le transport ne le charge pas lui-même. Il utilise le
[format PBSAPIToken](https://github.com/proxmox/proxmox-backup/blob/master/pbs-client/src/http_client.rs#L594-L599)
avec un jeton PBS dédié. Les paramètres PVE ne sont pas repris.
La connexion directe ignore les proxys d’environnement et refuse les
redirections. TLS vérifie le certificat et le nom DNS ou l’adresse IP.
L’argument facultatif `ca` désigne un fichier de confiance dédié qui remplace
les autorités système. Aucun mode sans validation n’est proposé.

Une instance est destinée à une séquence de 32 GET au maximum, échecs compris,
sans relance. Le budget partagé limite chaque corps à 8 Mio et le cumul à
32 Mio avant décodage JSON strict. Sans longueur annoncée, un corps atteignant
exactement le plafond est refusé pour éviter toute lecture supplémentaire.
Le délai par opération réseau est limité à 10 s. Le budget monotone de 60 s,
démarré à la construction, est coopératif et ne peut pas interrompre une
résolution DNS déjà en cours. Les erreurs `ErreurPBS` exposent un code local
sans en-têtes, corps HTTP ni message distant.

### Stockage TrueNAS SCALE en lecture seule

`labpilot.stockage.truenas.etat_stockage_truenas()` est accessible en Python,
hors catalogue. L’adaptateur cible l’[API 25.10](https://api.truenas.com/v25.10/)
et accepte les [versions stables](https://www.truenas.com/docs/scale/25.10/gettingstarted/versionnotes/)
25.10.0 à 25.10.7 ainsi que 25.10.0.1, 25.10.2.1 et 25.10.3.1.
Qualification documentaire et simulée uniquement. Après `auth.login_ex`
(`API_KEY_PLAIN`), `system.version` bloque toute lecture sur une version non qualifiée.

Installer les dépendances de `requirements.txt` (Python ≥ 3.11 pour `websockets`).
Renseigner les variables suivantes dans le fichier `.env` protégé chargé par
la configuration centrale. Garder uniquement des valeurs fictives sous Codex.

- `TRUENAS_URL` au format `wss://nas.example.test/api/current` (port explicite facultatif)
  et `TRUENAS_URL_AUTORISEE` contenant exactement la destination approuvée.
- `TRUENAS_IP` fixe l’adresse privée du pair (RFC 1918 ou IPv6 ULA).
  Une modification dans Pi-hole ne change pas cette adresse de connexion.
  Mettre à jour l’IP épinglée lors d’un changement d’adresse.
- `TRUENAS_CA_FILE` facultatif désigne le chemin absolu du fichier PEM de
  l’autorité de confiance. Vide, il laisse le magasin système actif. Renseigné,
  il le remplace sans repli. Le certificat doit toujours être valide et son SAN
  doit couvrir le nom DNS ou l’adresse IP littérale de l’URL.
- `TRUENAS_UTILISATEUR` et `TRUENAS_CLE_API` désignent le compte et sa clé dédiée.
  La clé hérite des droits du compte. Ne jamais la placer dans l’URL ou le dépôt.

Les [droits de lecture](https://api.truenas.com/v25.10/rbac.html) ci-dessous
décrivent les contrôles par méthode. `READONLY_ADMIN` couvre ces consultations
avec une visibilité plus large. Vérifier les privilèges effectifs du compte dédié.
Le connecteur ne modifie aucun droit.

| Méthode | Rôle de lecture | Limite par collecte |
|---|---|---|
| `pool.query` | `POOL_READ` | 32 pools, 256 VDEV, profondeur 0 à 8 |
| `disk.query` | `DISK_READ` | 128 disques |
| `pool.dataset.query` | `DATASET_READ` | 256 datasets et zvols confondus |
| `pool.snapshot.query` | `SNAPSHOT_READ` | 512 snapshots |
| `pool.scrub.query` | `POOL_SCRUB_READ` | 64 tâches |
| `replication.query` | `REPLICATION_TASK_READ` | 128 tâches |

Une session WSS directe (TLS ≥ 1.2) effectue au plus huit appels JSON-RPC
séquentiels, sans DNS, proxy, redirection ni repli REST. Budget réseau de
30 s, dont 6 s maximum pour l’ouverture et 6 s par appel, 8 Mio reçus après
déchiffrement, 2 Mio par message et 512 événements WebSocket, ouverture comprise.
Chaque requête d’inventaire demande une ligne supplémentaire pour détecter
une troncature. Ces bornes côté client ne limitent pas le travail interne du serveur.
Un refus RPC corrélé laisse les lectures indépendantes se poursuivre.
Une rupture du protocole interrompt la session et conserve les sections déjà lues.
La couverture concerne uniquement ce que le compte peut voir.

Les octets sont restitués en chaînes décimales exactes. La capacité physique
est celle du pool au sens ZFS. Les disques visibles dans la VM restent des
ressources logiques, même avec passthrough. Leur état provient uniquement
d’une correspondance unique avec un VDEV sur une topologie complète.
La ligne supplémentaire participe au contrôle des doublons.
Le type du VDEV décrit la redondance
déclarée. Les noms de disques, datasets et snapshots sont pseudonymisés.
Aucun total transversal n’est calculé. L’espace utilisé peut inclure des
descendants et la taille provisionnée d’un zvol est distincte de son occupation.
Le facteur de compression est exprimé en dix-millièmes.

Les tâches de scrub sont séparées du dernier scan rapporté par le pool.
Seul un scan de type `SCRUB` fournit ses dates et erreurs. La réplication
expose l’état et sa date disponible, sans déduire un historique de succès.
Aucune tâche, connexion SSH ou opération SMART n’est lancée.
Un champ indéterminé reste `inconnu`, une section inaccessible est
`indisponible` et les champs sans objet sont `non_applicable`.

## 🚀 Lancement et utilisation

Depuis la racine du dépôt, avec l'environnement Python activé :

```bash
npm run chat
```

Cette commande compile le projet TypeScript et lance le terminal interactif.

### Commandes du terminal

| Commande | Description |
|---|---|
| `/help` | Afficher l'aide |
| `/new` | Créer une nouvelle conversation |
| `/resume <id>` | Reprendre une conversation |
| `/quit` | Quitter le terminal |

Pour tester Proxmox, poser une question explicite, par exemple :

```text
Donne-moi l'état des nœuds et des machines du cluster Proxmox.
```

Pour vérifier les compteurs :

```text
Pour chaque type de machine, donne les nombres running,
stopped et unknown directement depuis le compteur
machines_par_type_et_etat fourni par l'outil.
Vérifie la cohérence du total.
```

Les réponses du modèle doivent être contrôlées par rapport aux résultats structurés de l'outil.

---

## 🧪 Tests et validation

Les [contrôles manuels de l’environnement réel](tests-env/README.md) sont réservés au compte `ubuntu` après autorisation humaine explicite, hors suites automatisées.

### Tests Python

Activer l'environnement virtuel si nécessaire :

```bash
source .venv/bin/activate
```

Exécuter les tests :

```bash
python -m pytest -q
```

Les tests unitaires Home Assistant utilisent un transport simulé pour vérifier les réponses nominales, les validations, les erreurs et le refus des redirections.

Vérifier la syntaxe Python :

```bash
python -m py_compile labpilot/agent/tools.py
```

### Tests TypeScript

Vérifier les types :

```bash
npm run typecheck
```

Compiler :

```bash
npm run build
```

Exécuter les tests TypeScript :

```bash
npm test
```

La commande `npm test` appelle `npm run test:ts`. Les 12 fichiers compilés autorisés sont énumérés dans [package.json](package.json). Le test d’intégration Ollama est exclu de cette liste.

La suite standard inclut les tests de contrat Python–TypeScript de Home Assistant et de Proxmox, avec transport HTTP et client Ollama simulés. Le scénario Proxmox vérifie les refus 401 et 403, une collecte OS partielle et la réussite d'un appel suivant dans le même processus Python. Les tests Python du transport couvrent aussi les délais, TLS, les redirections, les réponses invalides et l'assainissement des erreurs.

La validation hors réseau du chantier 3.3 — Outils réseau — totalise
**955 tests Python et 218 tests TypeScript réussis**. La suite standard couvre le
pont Python réel avec des sources fictives, la projection réseau, SQLite et
l’orchestration avec Ollama simulé. Les 103 cas de configuration et résolution
du [corpus Ollama](tests/fixtures/ollama_destinations.json) sont exécutés dans
les deux langages. La projection TypeScript utilise aussi des résultats
fictifs produits par les contrats Python.

#### Intégration manuelle avec Ollama réel

Exécuter `npm run test:integration` uniquement après autorisation d’accès
à l’instance Ollama cible. Depuis la racine, préparer la `.venv` et les
dépendances Node.js, une origine explicitement approuvée par les deux
variables de [configuration](#ollama), ainsi qu’un modèle installé qui
prend en charge les appels d’outils. Pour HTTPS, le magasin de confiance
de Node.js doit reconnaître le certificat de l’instance. Les scénarios
exercent aussi le pont et l’outil d’état système. Le comportement du modèle dépend de l’installation. Un scénario attend
aussi un nom de machine précis dans le résultat de l’outil d’état système.
Consulter le [fichier de test](tests-ts/ollama/ollama.test.ts) avant exécution.

### Vérifier les modifications Git

```bash
git diff --check
git status --short
```

Ces commandes permettent de repérer les erreurs de formatage et de vérifier quels fichiers ont été modifiés.

### Validation Proxmox

**Validation automatisée hors réseau.** Exécuter les suites Python et TypeScript ci-dessus avec des transports simulés. Vérifier les compteurs, les erreurs de configuration et de transport, la distinction entre panne globale et collecte individuelle, l'absence de données brutes dans les diagnostics et la poursuite des appels après erreur.

**Validation sur installation, uniquement avec autorisation.** Confirmer la résolution de l'hôte et l'accès au port HTTPS configuré, la confiance dans le CA et la correspondance du certificat avec l'hôte. Vérifier la configuration locale sans afficher les valeurs sensibles, puis l'authentification, les ACL effectives et la liste des nœuds et machines visibles avec le token. Vérifier la disponibilité du Guest Agent sur les VM ciblées. Les résultats des tests simulés couvrent le comportement du code. La validation de l'installation porte sur l'accès réel et les droits effectifs.

---

## 🛠️ Dépannage

### Erreurs Home Assistant

- **Configuration absente ou invalide** — vérifier la présence de l'URL et du jeton, ainsi que le format de l'URL et son protocole.
- **HTTP 401 ou 403** — le code 401 indique un refus d'authentification. Le code 403 indique des permissions insuffisantes. Vérifier le jeton ou ses droits selon le cas.
- **Autres erreurs HTTP, erreurs réseau ou délais dépassés** — le message distingue ces catégories. Vérifier la disponibilité du service et l'accessibilité de l'URL configurée.
- **JSON ou structure invalide** — vérifier que l'URL pointe vers l'API Home Assistant et que les réponses contiennent la version et la liste d'entités attendues.
- **Redirection refusée** — configurer l'URL finale. Le connecteur refuse toute redirection pour éviter de transmettre le jeton Bearer à une destination inattendue.

Les messages d'erreur sont assainis. Ils omettent le jeton, l'URL de redirection, les réponses brutes et les détails des exceptions. Le pont Python renvoie l'erreur sous forme de résultat d'outil. L'orchestrateur peut ensuite poursuivre les autres appels du même tour.

### Erreurs de consultation Proxmox

| Diagnostic | Vérification |
| --- | --- |
| Configuration absente ou invalide | Vérifier les trois [variables Proxmox](#proxmox), la base HTTPS finale et le format du token, sans afficher ses valeurs. |
| CA introuvable | Vérifier la présence de `certs/proxmox-root-ca.pem`. Obtenir le CA depuis une source fiable. |
| CA impossible à charger | Vérifier que le fichier est lisible et contient un CA au format PEM. |
| Validation TLS en échec | Vérifier la chaîne de confiance, l'expiration du certificat, le nom DNS ou l'adresse IP et l'horloge. Maintenir la validation TLS. |
| Connexion impossible ou délai dépassé | Vérifier la disponibilité du serveur et l'accessibilité de l'hôte et du port configurés. Le délai s'applique à chaque appel. |
| HTTP 401 — authentification refusée | Vérifier la validité du token, son identifiant complet et sa configuration locale. |
| HTTP 403 — permissions insuffisantes | Vérifier la route concernée, les ACL effectives et la séparation des privilèges du compte et du token. |
| Redirection HTTP refusée | Renseigner directement la base HTTPS finale qui sert les requêtes de l'API. |
| Autre erreur HTTP | Vérifier la disponibilité de l'API ou, si l'erreur ne concerne qu'une VM, la disponibilité de son agent invité. |
| JSON invalide ou structure inattendue | Vérifier que la route répond avec le JSON attendu. Le transport vérifie la présence de `data` et les outils valident la structure qu'ils exploitent. |

Un échec global figure dans `error.message`. Pour une VM dont la requête échoue, consulter `etat_collecte` puis `diagnostic_collecte` dans `machines`. Ces diagnostics excluent les identifiants du token, les corps de réponse et les en-têtes reçus. Le pont rejette les lignes de réponse invalides avec un message fixe et reste disponible pour la requête suivante.

### Nœud hors ligne et état `unknown`

Une valeur d'état JSON nulle est comptée comme `unknown`. Un nœud indisponible peut empêcher de déterminer l'état actuel de ses machines. `unknown` indique une information non disponible ou non déterminable ; cela ne signifie pas que la machine est arrêtée.

### Erreur Ollama

Vérifier d’abord la configuration décrite dans la section [Ollama](#ollama),
puis la disponibilité de l’API et du modèle. Les messages sont assainis.
Le pont conserve le type et le message publics de l’erreur Python.

| Catégorie | Codes et signification |
| --- | --- |
| Configuration | `ollama_configuration_absente` / `ollama_configuration_invalide` : origine manquante ou syntaxe refusée. `ollama_schema_non_autorise` : schéma refusé. |
| Politique | `ollama_politique_absente` / `ollama_politique_invalide` : liste manquante ou invalide. `ollama_destination_non_admissible` : IP hors des plages admises. `ollama_destination_non_approuvee` : origine absente de la politique. |
| Résolution | `ollama_resolution_echouee` : résolveur en échec ou indisponible. `ollama_resolution_delai_depasse` : budget expiré. `ollama_resolution_vide` : aucune adresse. `ollama_resolution_invalide` : structure, zone ou limite invalide. `ollama_resolution_interdite` : au moins une adresse interdite. |
| Connexion | `ollama_connexion` : connexion ou échange interrompu. `ollama_delai_depasse` : expiration signalée par le transport. `ollama_pair_inattendu` : IP ou port du pair différents du plan. |
| TLS | `ollama_tls` : chaîne de confiance ou identité TLS refusée, ou échec de la négociation. Vérifier les magasins de confiance, le SAN exact, la validité du certificat et l’horloge. |
| Réponse | `ollama_redirection_refusee` : redirection rejetée. `ollama_http` : statut HTTP en erreur. `ollama_reponse_invalide` : réponse ou structure inexploitable. |

---

## 🔐 Sécurité générale

Le dépôt doit pouvoir être rendu public sans nettoyage préalable.

Ne jamais versionner :

- les secrets et mots de passe ;
- les tokens API ;
- les clés privées ;
- les fichiers `.env` locaux ;
- les bases de conversations ;
- les données personnelles ;
- les configurations internes sensibles ;
- les exports de diagnostic contenant des secrets.

Les adresses, noms DNS et chemins spécifiques à une installation doivent être remplacés par des exemples dans la documentation publique.

Les fichiers de configuration d'exemple ne doivent contenir que des valeurs fictives ou des placeholders.

La sécurité doit reposer sur des contrôles effectifs :

- permissions minimales ;
- secrets hors du dépôt ;
- validation TLS ;
- traitement explicite des erreurs ;
- journalisation sans secrets ;
- confirmation humaine avant les futures actions sensibles.

> Tout ce qui est commité dans LabPilot doit pouvoir être rendu public sans nettoyage préalable.

---

## 🗺️ Feuille de route

Les cases cochées correspondent aux fonctionnalités déjà implémentées selon le code et la documentation disponibles. Une fonctionnalité partielle ou dont la validation complète reste à faire n'est pas déclarée terminée.

### Phase 1 — Fondations

- [x] Créer le dépôt GitHub.
- [x] Définir le nom et le périmètre initial du projet.
- [x] Définir les principes de sécurité.
- [x] Créer la structure initiale.
- [x] Mettre en place la configuration.
- [x] Communiquer avec le modèle IA local.
- [x] Séparer l'agent de la communication avec Ollama.
- [x] Mettre en place un historique de conversation.

### Phase 2 — Premier agent en lecture seule

- [x] Mettre en place la boucle de fonctionnement de l'agent.
- [x] Déclarer les outils et transmettre leurs arguments.
- [x] Exécuter les outils et renvoyer leurs résultats au modèle.
- [x] Générer une réponse finale à partir du résultat d'un outil.
- [x] Tester le choix automatique des outils.
- [x] Utiliser l'historique des conversations avec les outils.
- [x] Créer l'outil d'état du système.
- [x] Créer l'outil d'état du GPU.
- [x] Créer l'outil d'état d'Ollama.
- [x] Tester le raisonnement à partir des résultats.
- [x] Gérer plusieurs appels d'outils successifs.
- [x] Gérer les erreurs d'exécution.
- [x] Limiter les boucles d'appels d'outils.

### Phase 3 — Intégration du Homelab

- [x] Intégrer Home Assistant en lecture seule.
- [x] Récupérer les informations de version de Home Assistant.
- [x] Compter les entités et les répartir par domaine.
- [x] Fiabiliser le connecteur Home Assistant. Valider la configuration et les réponses, assainir les erreurs et bloquer les redirections HTTP.
- [x] Vérifier hors réseau le contrat Python / TypeScript de Home Assistant et la poursuite des appels après une erreur du connecteur.
- [x] Ajouter l'outil Proxmox en lecture seule.
- [x] Calculer les compteurs de machines par type et par état.
- [x] Déclarer l'outil Proxmox dans le catalogue TypeScript.
- [x] Ajouter l'inventaire des systèmes d'exploitation des VM QEMU via le QEMU Guest Agent.
- [x] Déclarer l'outil d'inventaire OS dans les catalogues Python et TypeScript.
- [x] Finaliser et valider la documentation Proxmox.
- [x] Ajouter des tests explicites pour les erreurs Proxmox : connexion, authentification, permissions et réponses invalides.
- [x] Ajouter des outils réseau.
- [ ] Valider les outils réseau sur les équipements réels et avec Ollama réel, après autorisation.
- [ ] Ajouter des outils de stockage.
  - [x] 3.4.1 — Contrats communs.
  - [x] 3.4.2 — Stockage Linux local.
  - [x] 3.4.3 — Stockages Proxmox.
  - [x] 3.4.4 — Volumes VM et LXC.
  - [x] 3.4.5 — TrueNAS.
  - [ ] 3.4.6 — Supervision des sauvegardes.
    - [x] 3.4.6.1 — Inventaire des tâches de sauvegarde Proxmox VE.
    - [x] 3.4.6.2 — Inventaire des sauvegardes existantes.
    - [x] 3.4.6.3 — Analyse de la couverture, de l'ancienneté et des échecs.
      - [x] 3.4.6.3-A — Inventaire des VM et CT Proxmox VE pour l’analyse des sauvegardes.
      - [x] 3.4.6.3-B — Collecte de l’historique des exécutions de sauvegarde Proxmox VE.
      - [x] 3.4.6.3-C — Moteur d’analyse déterministe.
      - [x] 3.4.6.3-D — Assemblage et validation globale.
    - [ ] 3.4.6.4 — Connecteur Proxmox Backup Server.
      - [x] 3.4.6.4-A — Transport HTTPS sécurisé PBS.
    - [ ] 3.4.6.5 — Tests et validation.
  - [ ] 3.4.7 — Intégration au catalogue Python et TypeScript.
  - [ ] 3.4.8 — Documentation, audit et validation globale.
  - [ ] 3.4.9 — Clôture Git et intégration dans main.
- [ ] Valider les outils de stockage sur les équipements réels et avec Ollama réel, après autorisation.
- [ ] Ajouter des outils de supervision.
- [ ] Améliorer les rapports d'état.

### Phase 4 — Automatisation contrôlée

- [ ] Définir les actions autorisées.
- [ ] Mettre en place les demandes de confirmation.
- [ ] Journaliser les actions sans exposer de secrets.
- [ ] Définir les permissions par action.
- [ ] Tester les erreurs et les situations de récupération.
- [ ] Empêcher les actions dangereuses non confirmées.

### Phase 5 — Architecture de production

- [ ] Séparer LabPilot du serveur de modèle IA.
- [ ] Déployer LabPilot comme service indépendant.
- [ ] Conteneuriser l'application.
- [ ] Étudier un déploiement K3s.
- [ ] Améliorer la supervision.
- [ ] Renforcer la sécurité.

---

### Phase 6 — Veille et informations externes

- [ ] Définir une architecture modulaire de collecte des informations.
- [ ] Intégrer des flux RSS d’actualités.
- [ ] Intégrer une source météo adaptée.
- [ ] Collecter les alertes et actualités météorologiques pertinentes.
- [ ] Filtrer, dédupliquer et classer les informations.
- [ ] Produire des synthèses à partir des informations collectées.
- [ ] Permettre la sélection des sources et des sujets suivis.

### Phase 7 — Veille de sécurité du Homelab

**État : première brique d'audit CVE implémentée ; validation de l'applicabilité et automatisation encore à développer.**

- [ ] Inventorier les composants du Homelab et leurs versions.
  - [x] Récupérer les informations OS des VM QEMU en fonctionnement via le QEMU Guest Agent.
  - [ ] Compléter et valider l'inventaire des versions des logiciels et services installés.
- [ ] Collecter les CVE et avis de sécurité depuis des sources fiables.
  - [x] Interroger l'API publique NVD pour rechercher des CVE candidates par produit/version.
  - [x] Intégrer le Debian Security Tracker pour les VM Debian prises en charge (Debian 11, 12 et 13), avec rapprochement sur l'inventaire réel des paquets installés.
  - [ ] Ajouter et valider d'autres sources spécialisées et avis fournisseurs pour les systèmes présents dans le Homelab.
- [ ] Identifier les vulnérabilités potentiellement applicables.
  - [x] Distinguer les résultats candidats des vulnérabilités confirmées dans le contrat de résultat.
  - [ ] Vérifier les CPE, versions affectées et preuves avant de conclure sur l'applicabilité.
- [ ] Vérifier les versions affectées et les correctifs disponibles.
  - [ ] Intégrer les règles et données propres aux distributions et produits concernés.
  - [ ] Vérifier les versions corrigées et les avis de sécurité des fournisseurs.
- [ ] Générer des rapports de vulnérabilités priorisés.
  - [ ] Définir la priorisation selon la sévérité, l'exposition et le contexte Homelab.
  - [ ] Produire un rapport exploitable avec les preuves, les incertitudes et les recommandations.
- [ ] Automatiser les contrôles périodiques et les rapports.
  - [ ] Définir une planification, la gestion des erreurs et l'historique des audits.
- [ ] Préparer des recommandations de remédiation sans appliquer automatiquement les actions risquées.

**Travaux techniques déjà réalisés :**
- [x] Normaliser la structure des résultats CVE et conserver les champs historiques nécessaires à la compatibilité.
- [x] Valider la structure du contrat et les statuts autorisés.
- [x] Normaliser les erreurs et réponses invalides afin qu'un échec sur une machine n'interrompe pas tout l'audit.
- [x] Détecter séparément TrueNAS et Home Assistant OS pour éviter une recherche générique trompeuse sur un OS sous-jacent.
- [x] Ajouter la validation structurelle et la cohérence des preuves associées aux statuts CVE.
- [ ] Vérifier automatiquement l'applicabilité réelle à partir des CPE, des plages de versions affectées et des avis fournisseurs.
- [x] Ajouter un connecteur Debian fondé sur le Debian Security Tracker et l'inventaire des paquets via QEMU Guest Agent.
- [ ] Ajouter ou intégrer des connecteurs adaptés à Nextcloud, TrueNAS, Home Assistant OS et, plus tard, k3s.
- [x] Exécuter la suite de tests Python après l'ajout des preuves structurées (147 tests réussis lors de la dernière validation locale).
- [x] Vérifier la compilation TypeScript et la suite de tests TypeScript (39 tests réussis lors de la dernière validation locale).

### Phase 8 — Audit de sécurité et pentest automatisé

- [ ] Définir le périmètre autorisé et les règles d’exécution.
- [ ] Réaliser des contrôles de configuration et de sécurité.
- [ ] Automatiser la détection et la validation non destructive des vulnérabilités.
- [ ] Ajouter des tests ciblés sur les services explicitement autorisés.
- [ ] Encadrer les tests intrusifs par des limites et des confirmations.
- [ ] Produire des rapports avec preuves, risques et mesures correctives.
- [ ] Vérifier les corrections après remédiation.
- [ ] Étudier des scénarios d’exploitation contrôlée dans un environnement isolé.
- [ ] Valider le processus complet avant toute extension à d’autres systèmes.

## 📁 Structure du projet

Principaux fichiers présents dans le dépôt. Les répertoires d’environnement,
de données locales et de compilation sont exclus de cette présentation.

| Emplacement | Responsabilité |
| --- | --- |
| [`labpilot.py`](labpilot.py), [`labpilot/agent/agent.py`](labpilot/agent/agent.py), [`labpilot/ollama/ollama.py`](labpilot/ollama/ollama.py) | Démonstration autonome, boucle d’outils et client Ollama Python. |
| [`labpilot/ollama/ollama_securite.py`](labpilot/ollama/ollama_securite.py), [`labpilot/ollama/ollama_resolution.py`](labpilot/ollama/ollama_resolution.py) | Politique, transport sécurisé et programme de résolution système partagé. |
| [`labpilot/commun/configuration.py`](labpilot/commun/configuration.py), [`labpilot/agent/tools.py`](labpilot/agent/tools.py) | Configuration, catalogue et registre d’exécution Python. |
| [`labpilot/bridge/bridge.py`](labpilot/bridge/bridge.py), [`labpilot/commun/json_strict.py`](labpilot/commun/json_strict.py) | Pont Python persistant et contrôle des constantes JSON. |
| [`labpilot/proxmox/proxmox_http.py`](labpilot/proxmox/proxmox_http.py), [`labpilot/proxmox/proxmox_guest_agent.py`](labpilot/proxmox/proxmox_guest_agent.py) | Transport Proxmox HTTPS et collecte Debian via le Guest Agent. |
| [`labpilot/reseau/reseau_contrats.py`](labpilot/reseau/reseau_contrats.py), [`labpilot/reseau/reseau_local.py`](labpilot/reseau/reseau_local.py), [`labpilot/reseau/reseau_proxmox.py`](labpilot/reseau/reseau_proxmox.py) | Contrats réseau, inventaire local et inventaires des nœuds et invités Proxmox. |
| [`labpilot/reseau/audit_mac_proxmox.py`](labpilot/reseau/audit_mac_proxmox.py), [`labpilot/reseau/audit_mac_collecte.py`](labpilot/reseau/audit_mac_collecte.py), [`labpilot/reseau/audit_mac_contrats.py`](labpilot/reseau/audit_mac_contrats.py) | Point d’entrée, collecte supervisée et contrat d’agrégation de l’audit MAC. |
| [`labpilot/securite/security_connectors.py`](labpilot/securite/security_connectors.py), [`labpilot/securite/security_contracts.py`](labpilot/securite/security_contracts.py), [`labpilot/securite/nvd_applicability.py`](labpilot/securite/nvd_applicability.py) | Sélection des connecteurs, contrats CVE et évaluation CPE des configurations NVD. |
| [`labpilot/securite/debian_security.py`](labpilot/securite/debian_security.py), [`labpilot/securite/debian_security_connector.py`](labpilot/securite/debian_security_connector.py) | Rapprochement Debian Security Tracker et connecteur Debian pour l’audit CVE. |
| [`src/index.ts`](src/index.ts), [`src/interface/terminal.ts`](src/interface/terminal.ts), [`src/commun/configuration.ts`](src/commun/configuration.ts) | Démarrage, terminal interactif et configuration TypeScript. |
| [`src/labpilot.ts`](src/labpilot.ts), [`src/outils/outils.ts`](src/outils/outils.ts), [`src/commun/types.ts`](src/commun/types.ts) | Catalogue TypeScript, validation des paramètres et types des échanges. |
| [`src/agent/orchestrateur.ts`](src/agent/orchestrateur.ts), [`src/ollama/ollama.ts`](src/ollama/ollama.ts), [`src/bridge/pont-python.ts`](src/bridge/pont-python.ts) | Boucle d’outils, envoi à Ollama et client du pont Python. |
| [`src/ollama/ollama-securite.ts`](src/ollama/ollama-securite.ts), [`src/ollama/ollama-resolution.ts`](src/ollama/ollama-resolution.ts), [`src/bridge/environnement-python.ts`](src/bridge/environnement-python.ts) | Politique et transport Ollama côté Node.js, supervision DNS et localisation de la venv. |
| [`src/outils/projection-resultats-reseau.ts`](src/outils/projection-resultats-reseau.ts) | Vue déterministe des résultats réseau destinée à Ollama. |
| [`src/conversations/service-conversations.ts`](src/conversations/service-conversations.ts), [`src/conversations/historique.ts`](src/conversations/historique.ts), [`src/conversations/depot-conversations.ts`](src/conversations/depot-conversations.ts), [`src/conversations/depot-conversations-sqlite.ts`](src/conversations/depot-conversations-sqlite.ts) | Service de conversations, historique et dépôt SQLite. |
| [`labpilot/stockage/`](labpilot/stockage/) | Budget, contrats et supervision des processus communs aux collecteurs. |
| [`linux/`](labpilot/stockage/linux/), [`zfs/`](labpilot/stockage/zfs/), [`smart/`](labpilot/stockage/smart/) | Stockage local Linux, rapports ZFS et SMART en simulation uniquement. |
| [`tests/`](tests/) | Tests Python par domaine, avec [fixtures communes](tests/conftest.py) et [données partagées](tests/fixtures/). |
| [`tests-ts/`](tests-ts/) | Tests TypeScript du catalogue, de l’orchestration, du pont, de la projection et de SQLite. |
| [`tests/ollama/test_ollama_securite.py`](tests/ollama/test_ollama_securite.py), [`tests/ollama/test_etat_ollama.py`](tests/ollama/test_etat_ollama.py), [`tests-ts/ollama/ollama-securite.test.ts`](tests-ts/ollama/ollama-securite.test.ts) | Corpus commun, transports simulés, démarrage et diagnostic de l’état Ollama via le pont. |
| [`tests-ts/fixtures/pont_reseau.py`](tests-ts/fixtures/pont_reseau.py), [`tests-ts/fixtures/projection_reseau.py`](tests-ts/fixtures/projection_reseau.py) | Sources réseau fictives pour le pont et résultats générés à partir des contrats Python. |
| [`.env.example`](.env.example), [`requirements.txt`](requirements.txt), [`package.json`](package.json), [`package-lock.json`](package-lock.json), [`tsconfig.json`](tsconfig.json) | Modèle de configuration publique, dépendances, scripts et compilation. |

---

## 📄 Licence et contribution

LabPilot est distribué sous licence [MIT](LICENSE).

Vous êtes libre d'utiliser, de copier, de modifier et de distribuer ce logiciel, y compris à des fins commerciales, sous réserve de conserver les mentions de copyright et de licence.

Consultez le fichier [LICENSE](LICENSE) pour connaître les conditions complètes.

---

Les contributions seront très prochainement ouvertes.

## 🌦️ Veille, météo, CVE et pentest

Les flux RSS, la veille météo et le pentest automatisé restent des objectifs de la feuille de route. La recherche de CVE dispose désormais d'un premier outil dédié utilisant l'API publique NVD.

### Recherche de CVE

L'outil `rechercher_cve` interroge l'API NVD à partir d'un nom de produit et d'une version.

Paramètres :
- `produit` : nom du logiciel ou du produit recherché ;
- `version` : version à examiner ;
- `limite` : nombre maximal de résultats, de 1 à 20 (20 par défaut).

Les résultats peuvent inclure l'identifiant CVE, la description en anglais, le score CVSS lorsqu'il est disponible, les dates de publication et de modification, ainsi que les références associées. L'adaptateur de l'audit expose également une représentation normalisée commune aux futurs connecteurs, tout en conservant les champs historiques utilisés par l'outil.

**Limites importantes :**
- une recherche par mots-clés ne prouve pas qu'une CVE affecte effectivement le produit installé ;
- l'applicabilité doit être vérifiée à partir des versions affectées, des CPE et des avis de sécurité du fournisseur ;
- l'absence de résultat ne garantit pas l'absence de vulnérabilité ;
- la disponibilité de l'API et la qualité des informations retournées dépendent de la source NVD.

Cet outil est destiné à la veille et à l'analyse en lecture seule. Il ne corrige pas les vulnérabilités et ne lance aucun test intrusif.

La démarche de sécurité évoluera progressivement : inventaire des systèmes, recherche de vulnérabilités candidates, vérification de leur applicabilité, puis contrôles non destructifs sur les systèmes autorisés.

### Audit CVE des VM Proxmox

L’outil Python `audit_cve_proxmox` automatise les premières étapes de la recherche de vulnérabilités sur les machines virtuelles QEMU en fonctionnement. Il privilégie un connecteur de sécurité spécialisé lorsqu'il est enregistré pour le système détecté ; pour Debian, il utilise le Debian Security Tracker et l'inventaire réel des paquets.

**Fonctionnement :**
1. Collecte les informations du système d'exploitation via `inventaire_os_proxmox` et le QEMU Guest Agent.
2. Ignore les machines dont l'OS ou la version ne sont pas identifiés.
3. Utilise le connecteur de sécurité enregistré lorsqu'il existe. Pour Debian 11, 12 et 13, collecte les paquets installés via le QEMU Guest Agent puis rapproche leurs paquets sources et versions du Debian Security Tracker. À défaut de connecteur spécialisé, utilise la recherche NVD par produit/version lorsque celle-ci est autorisée.
4. Conserve les résultats normalisés détaillés, limite séparément la liste résumée affichée et traite les erreurs individuellement afin qu'un échec de recherche ne bloque pas l'audit des autres machines.

**Paramètre :**
- `limite_par_machine` : nombre maximal de CVE candidates recherchées par machine, de 1 à 20 (20 par défaut).

**États possibles de l'audit :**
- `terminee` : recherche effectuée ;
- `ignoree_os_non_identifie` : système d'exploitation non identifié ou collecte incomplète ;
- `ignoree_version_inconnue` : version du système inconnue ;
- `erreur_recherche_cve` : recherche NVD impossible ou réponse invalide ;
- `connecteur_securite_termine` : audit terminé par un connecteur de sécurité spécialisé ;
- `erreur_connecteur_securite` : connecteur spécialisé indisponible ou en erreur.

**Résultat CVE normalisé :**

Pour préparer l'intégration de sources spécialisées, les réponses de recherche peuvent être converties vers un contrat commun contenant `produit`, `version_detectee`, `source`, `disponible`, `erreur` et `resultats`. Chaque avis normalisé comprend `identifiant`, `versions_affectees`, `version_corrigee`, `statut`, `preuve` et `date_verification`. Le champ historique `preuve` reste une liste de chaînes pour préserver la compatibilité. Le champ complémentaire `preuves_structurees` fournit la traçabilité détaillée.

Pour Debian, le connecteur conserve notamment le paquet source, la version source installée, les paquets binaires associés et la date de vérification. Les résultats sont dédupliqués par avis CVE et paquet source/version afin d'éviter les répétitions dues à plusieurs paquets binaires issus d'une même source. La liste résumée `cve` est limitée par `limite_par_machine` (20 par défaut), tandis que `resultat_cve_normalise` conserve les résultats détaillés.

Les statuts actuellement autorisés sont :
- `candidate` : résultat documentaire ou référence trouvé ; aucune applicabilité n'est démontrée ;
- `potentiellement_affectee` : une source officielle indique une vulnérabilité ouverte, mais son applicabilité à la version installée reste à vérifier ;
- `affectee_confirmee` : une preuve explicite d'applicabilité à la version installée est présente et cohérente avec la preuve de cette version ;
- `non_affectee` : une preuve officielle de non-applicabilité est fournie. Pour Debian, le connecteur utilise notamment `fixed_version=0` dans le contexte de la distribution examinée ;
- `correctif_disponible` : une version corrigée est identifiée et concorde avec une preuve structurée ;
- `verification_incomplete` : les données sont insuffisantes ou contradictoires pour conclure.

### Preuves CVE structurées

Le contrat conserve `preuve` sous forme de liste de chaînes pour préserver la compatibilité avec les consommateurs existants. Il ajoute `preuves_structurees`, une liste d'objets comportant obligatoirement quatre champs :

- `source` : origine de l'information (par exemple Debian Security Tracker, NVD ou inventaire QEMU Guest Agent) ;
- `type` : nature de la preuve ;
- `valeur` : valeur ou élément observé ;
- `contexte` : dictionnaire de précisions permettant d'interpréter et de rapprocher la preuve.

Les types actuellement reconnus comprennent `reference`, `statut_officiel`, `version_corrigee`, `version_installee`, `comparaison_versions`, `non_applicabilite` et `applicabilite_confirmee`.

Le validateur contrôle la forme des preuves et certaines cohérences nécessaires au statut annoncé :
- `affectee_confirmee` exige une preuve `applicabilite_confirmee` et une preuve `version_installee` concordantes ; une simple référence ne suffit pas ;
- `non_affectee` exige une preuve `non_applicabilite` avec la valeur `fixed_version=0` ;
- `correctif_disponible` exige une version corrigée non vide et une preuve `version_corrigee` de même valeur.

Pour Debian, un statut officiel `open` reste `potentiellement_affectee` : il ne permet jamais, à lui seul, de confirmer l'applicabilité à la version installée. De même, la comparaison avec une version corrigée ne suffit pas à confirmer qu'une CVE affecte effectivement cette version.

**Limite du validateur :** il vérifie la structure et la cohérence interne des informations déclarées. Il ne consulte pas indépendamment les sources et ne garantit donc pas la véracité d'une preuve externe. Avant de confirmer une CVE candidate, établir l’applicabilité au produit et à la version installée à partir des CPE, des plages de versions affectées et des avis du fournisseur.

À ce stade, la recherche NVD par mots-clés classe toujours ses résultats comme `candidate` ; ses références documentaires ne constituent pas des preuves d'applicabilité.

### Moteur d'applicabilité NVD (CPE)

LabPilot dispose d'un premier moteur d'évaluation des configurations CPE retournées par l'API NVD 2.0. Il vise à déterminer si les critères techniques déclarés par NVD correspondent à un logiciel et à sa version installée.

Les configurations NVD sont conservées dans les résultats de `rechercher_cve` et dans les avis normalisés produits par `adapter_resultat_nvd_cve`. Le contrat CVE accepte ce champ complémentaire sous la forme d'une liste de configurations.

**Fonctionnement du moteur :**

Le module `labpilot/securite/nvd_applicability.py` expose la fonction `evaluer_applicabilite_nvd`, qui prend en entrée :
- `cpe_cible` : CPE 2.3 du logiciel à examiner ;
- `version_installee` : version réellement installée ;
- `configurations` : configurations CPE fournies par NVD.

L'évaluation prend notamment en compte :
- les composants du CPE et les jokers `*` et `-` ;
- les versions exactes et les bornes inclusives ou exclusives ;
- les opérateurs logiques `AND` et `OR` ;
- les nœuds imbriqués et les négations ;
- les configurations alternatives fournies par NVD.

**Résultats possibles :**

- `correspondance` : les critères évaluables correspondent au logiciel et à sa version ;
- `non_correspondance` : les critères évaluables ne correspondent pas ;
- `indeterminee` : les informations sont absentes, invalides, contradictoires ou insuffisantes pour conclure.

**Limites actuelles :**

- Le moteur ne couvre pas encore l'intégralité de la grammaire et des règles de comparaison CPE 2.3.
- La comparaison des versions est volontairement limitée aux formats numériques simples. Les versions spécifiques à Debian, RPM ou comportant des suffixes tels que `rc`, `beta` ou `ubuntu` restent indéterminées.
- Les critères environnementaux (`vulnerable=false`) ne peuvent pas être évalués avec le seul CPE du logiciel cible.
- Une correspondance CPE ne constitue pas une preuve indépendante de vulnérabilité.

**Règle de sécurité :** le moteur ne confirme jamais directement une CVE. Une correspondance indique uniquement que les critères NVD correspondent au périmètre évalué. La confirmation nécessite toujours des preuves complémentaires cohérentes avec la version réellement installée.

À ce stade, le moteur constitue une brique d'analyse indépendante. Son intégration dans le processus complet d'audit CVE reste à réaliser.

**Systèmes spécialisés :**
- TrueNAS est détecté séparément ; en l'absence de version produit fiable et de connecteur adapté, l'audit évite de traiter son noyau comme une version Debian générique.
- Home Assistant OS est détecté séparément et ignoré par la recherche NVD générique tant qu'une source spécialisée n'est pas intégrée.
- Les erreurs et réponses invalides d'une recherche sont normalisées sans interrompre l'audit des autres machines.

**Limites et sécurité :**
- L'audit porte sur les VM QEMU en fonctionnement ; il ne couvre pas les conteneurs LXC.
- La collecte de l'OS nécessite un QEMU Guest Agent opérationnel et accessible.
- Les résultats NVD sont des CVE candidates issues d'une recherche par mots-clés. Ils ne prouvent pas qu'une vulnérabilité affecte effectivement la machine.
- Les CPE, les versions affectées et les avis de sécurité des fournisseurs doivent être vérifiés avant toute conclusion.
- L'outil fonctionne en lecture seule : il ne corrige pas les vulnérabilités, ne modifie pas les machines et ne lance aucun test intrusif.

## 📌 État actuel du projet

LabPilot possède un premier socle fonctionnel comprenant :

- une orchestration TypeScript ;
- une communication avec Ollama ;
- un pont Python persistant ;
- un catalogue d'outils ;
- une boucle d'appels d'outils avec limite d'itérations ;
- un historique de conversation persistant avec SQLite ;
- quatre outils réseau et une projection déterministe pour Ollama ;
- des outils de supervision du système, du GPU et d'Ollama ;
- une intégration Home Assistant en lecture seule ;
- une intégration Proxmox en lecture seule ;
- un inventaire des systèmes d'exploitation des VM QEMU via le QEMU Guest Agent ;
- un audit CVE des VM QEMU avec recherche NVD générique et connecteur Debian basé sur l'inventaire des paquets et le Debian Security Tracker ;
- des tests unitaires Python et TypeScript.

L'interprétation du modèle peut rester imparfaite. Les informations techniques doivent être vérifiées à partir des résultats structurés des outils.

La validation structurelle des preuves CVE est désormais en place. La prochaine étape consiste à vérifier techniquement l'applicabilité à partir des CPE, des plages de versions affectées et des avis fournisseurs, puis à intégrer progressivement des sources spécialisées pour les produits présents dans le Homelab.
