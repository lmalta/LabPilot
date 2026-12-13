import type { MessageUser, ToolDefinition } from "./commun/types.js";

export interface InformationsLabPilot {
  nom: string;
  version: string;
  langage: string;
}

export function obtenirInformations(): InformationsLabPilot {
  return {
    nom: "LabPilot",
    version: "0.1.0",
    langage: "TypeScript",
  };
}

export function creerMessageUtilisateur(
  contenu: string,
): MessageUser {
  return {
    role: "user",
    content: contenu,
  };
}

export const definitionsOutils: ToolDefinition[] = [
  {
    type: "function",
    function: {
      name: "heure_actuelle",
      description: "Retourne l heure actuelle.",
      parameters: {
        type: "object",
        properties: {},
        required: [],
      },
    },
  },
  {
    type: "function",
    function: {
      name: "heure_dans",
      description: "Retourne l heure dans un nombre de minutes donné.",
      parameters: {
        type: "object",
        properties: {
          minutes: {
            type: "integer",
            description: "Nombre de minutes à ajouter à l heure actuelle.",
          },
        },
        required: ["minutes"],
      },
    },
  },
  {
    type: "function",
    function: {
      name: "etat_systeme",
      description: "Retourne l état actuel du système.",
      parameters: {
        type: "object",
        properties: {},
        required: [],
      },
    },
  },
  {
    type: "function",
    function: {
      name: "etat_gpu",
      description: "Retourne l état des GPU NVIDIA visibles par le système.",
      parameters: {
        type: "object",
        properties: {},
        required: [],
      },
    },
  },
  {
    type: "function",
    function: {
      name: "etat_ollama",
      description:
        "Retourne l état du serveur Ollama, les modèles disponibles et les modèles actuellement actifs.",
      parameters: {
        type: "object",
        properties: {},
        required: [],
      },
    },
  },
  {
    type: "function",
    function: {
      name: "etat_home_assistant",
      description:
        "Retourne la version de Home Assistant, le nombre d'entités et leur répartition par domaine. Cet outil est en lecture seule.",
      parameters: {
        type: "object",
        properties: {},
        required: [],
      },
    },
  },
  {
    type: "function",
    function: {
      name: "etat_proxmox",
      description:
        "Consulte en lecture seule le cluster Proxmox. " +
        "Les champs type, id, nom, noeud et etat proviennent " +
        "des données de l'API. Le type vaut VM ou conteneur " +
        "et ne doit jamais être déduit de l'état. Les états " +
        "possibles comprennent running, stopped et unknown. " +
        "Un état unknown n'est pas un état stopped. " +
        "Si le nom vaut null, il est inconnu et ne doit pas " +
        "être inventé. Pour les totaux, utilise les compteurs " +
        "fournis par l'outil. Les compteurs machines_par_type et " +
        "machines_par_etat donnent les totaux de référence. " +
        "Pour une répartition croisée par type et état, utilise " +
        "directement machines_par_type_et_etat. Ce compteur " +
        "contient les états running, stopped et unknown, avec " +
        "des valeurs à zéro si nécessaire. Ne reconstruis pas " +
        "cette répartition à partir de la liste détaillée. " +
        "Si tu fournis un détail par état ou par nœud, vérifie " +
        "que les nombres correspondent exactement aux données. " +
        "Ne présente pas de répartition que tu ne peux pas " +
        "vérifier. Le total des états doit être égal au nombre " +
        "total de machines.",
      parameters: {
        type: "object",
        properties: {},
        required: [],
      },
    },
  },
  {
    type: "function",
    function: {
      name: "inventaire_os_proxmox",
      description:
        "Collecte en lecture seule les informations du système " +
        "d'exploitation des VM QEMU en fonctionnement via leur " +
        "agent invité Proxmox. Une collecte peut être indisponible " +
        "si l'agent ne répond pas. Cet outil ne détecte pas les CVE " +
        "et ne couvre pas les conteneurs LXC.",
      parameters: {
        type: "object",
        properties: {},
        required: [],
      },
    },
  },
  {
    type: "function",
    function: {
      name: "rechercher_cve",
      description:
        "Recherche des CVE candidates dans la base publique NVD " +
        "à partir d'un nom de produit et d'une version. " +
        "Les résultats sont indicatifs et ne prouvent pas " +
        "l'applicabilité d'une CVE au produit ou à sa version. " +
        "Cet outil est en lecture seule.",
      parameters: {
        type: "object",
        properties: {
          produit: {
            type: "string",
            description: "Nom du produit à rechercher, par exemple OpenSSH.",
          },
          version: {
            type: "string",
            description: "Version exacte à rechercher, par exemple 9.8.",
          },
          limite: {
            type: "integer",
            description: "Nombre maximal de résultats, entre 1 et 20.",
          },
        },
        required: ["produit", "version"],
      },
    },
  },
  {
    type: "function",
    function: {
      name: "etat_reseau_local",
      description:
        "Consulte en lecture seule les interfaces, adresses et routes observées dans " +
        "l’espace réseau du processus LabPilot. Une collecte partielle conserve les données exploitables " +
        "et indique les limites rencontrées.",
      parameters: {
        type: "object",
        properties: {},
        required: [],
        additionalProperties: false,
      },
    },
  },
  {
    type: "function",
    function: {
      name: "inventaire_reseau_noeud_proxmox",
      description:
        "Consulte le réseau d’un nœud Proxmox visible en lecture seule. Distingue " +
        "la configuration et les relations déclarées de l’activité rapportée. Une " +
        "collecte partielle conserve les sections exploitables et signale leurs limites.",
      parameters: {
        type: "object",
        properties: {
          noeud: { type: "string", description: "Nom du nœud Proxmox visible." },
        },
        required: ["noeud"],
        additionalProperties: false,
      },
    },
  },
  {
    type: "function",
    function: {
      name: "inventaire_reseau_invite_proxmox",
      description:
        "Consulte en lecture seule la configuration réseau déclarée d’une VM QEMU ou " +
        "d’un conteneur LXC visible. L’observation des interfaces d’un invité actif " +
        "est facultative et doit être demandée explicitement. Les données déclarées " +
        "et observées restent distinctes. Une collecte partielle conserve les données exploitables.",
      parameters: {
        type: "object",
        properties: {
          vmid: {
            type: "integer",
            minimum: 1,
            maximum: Number.MAX_SAFE_INTEGER,
            description: "Identifiant entier strictement positif de l’invité.",
          },
          observer: {
            type: "boolean",
            default: false,
            description: "Demande explicitement l’observation des interfaces.",
          },
        },
        required: ["vmid"],
        additionalProperties: false,
      },
    },
  },
  {
    type: "function",
    function: {
      name: "audit_mac_proxmox",
      description:
        "Sur demande explicite, recherche en lecture seule les MAC dupliquées dans les " +
        "configurations déclarées des VM QEMU et conteneurs LXC visibles, y compris arrêtés. " +
        "La collecte est bornée et une restitution partielle couvre uniquement les données exploitables. " +
        "Un doublon déclaré ne prouve aucun conflit réseau réel ni un domaine L2 commun.",
      parameters: {
        type: "object",
        properties: {},
        required: [],
        additionalProperties: false,
      },
    },
  },
];
