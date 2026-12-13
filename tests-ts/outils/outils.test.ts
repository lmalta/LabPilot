
import assert from "node:assert/strict";
import test from "node:test";
import processusEnfants from "node:child_process";
import { syncBuiltinESMExports } from "node:module";

import { definitionsOutils } from "../../src/labpilot.js";
import type { ToolExecution, ToolResult } from "../../src/commun/types.js";
import { executerOutil } from "../../src/outils/outils.js";
import { PontPython } from "../../src/bridge/pont-python.js";

const outilsAttendus = [
  "heure_actuelle",
  "heure_dans",
  "etat_systeme",
  "etat_gpu",
  "etat_ollama",
  "etat_home_assistant",
  "etat_proxmox",
  "inventaire_os_proxmox",
  "rechercher_cve",
  "etat_reseau_local",
  "inventaire_reseau_noeud_proxmox",
  "inventaire_reseau_invite_proxmox",
  "audit_mac_proxmox",
];

test("l'outil heure_actuelle est correctement défini", () => {
  const outil = definitionsOutils.find(
    (outil) => outil.function.name === "heure_actuelle",
  );

  assert.ok(outil);
  assert.equal(outil.type, "function");
  assert.equal(outil.function.parameters.type, "object");
});

test("l'outil heure_dans est correctement défini", () => {
  const outil = definitionsOutils.find(
    (outil) => outil.function.name === "heure_dans",
  );

  assert.ok(outil);
  assert.equal(outil.type, "function");
  assert.equal(outil.function.parameters.type, "object");
  assert.ok("minutes" in outil.function.parameters.properties);
  assert.deepEqual(outil.function.parameters.required, ["minutes"]);
});

test("l'outil etat_systeme est correctement défini", () => {
  const outil = definitionsOutils.find(
    (outil) => outil.function.name === "etat_systeme",
  );

  assert.ok(outil);
  assert.equal(outil.type, "function");
  assert.equal(outil.function.parameters.type, "object");
});

test("l'outil etat_gpu est correctement défini", () => {
  const outil = definitionsOutils.find(
    (outil) => outil.function.name === "etat_gpu",
  );

  assert.ok(outil);
  assert.equal(outil.type, "function");
  assert.equal(outil.function.parameters.type, "object");
});

test("l'outil etat_ollama est correctement défini", () => {
  const outil = definitionsOutils.find(
    (outil) => outil.function.name === "etat_ollama",
  );

  assert.ok(outil);
  assert.equal(outil.type, "function");
  assert.equal(outil.function.parameters.type, "object");
});

test("l'outil etat_home_assistant est correctement défini", () => {
  const outil = definitionsOutils.find(
    (outil) => outil.function.name === "etat_home_assistant",
  );

  assert.ok(outil);
  assert.equal(outil.type, "function");
  assert.equal(outil.function.parameters.type, "object");
  assert.deepEqual(outil.function.parameters.required, []);
});

test("l'outil etat_proxmox est correctement défini", () => {
  const outil = definitionsOutils.find(
    (outil) => outil.function.name === "etat_proxmox",
  );

  assert.ok(outil);
  assert.equal(outil.type, "function");
  assert.equal(outil.function.parameters.type, "object");
});

test("le catalogue contient exactement les treize outils attendus sans doublon", () => {
  assert.deepEqual(
    definitionsOutils.map((outil) => outil.function.name),
    outilsAttendus,
  );
});

test("les quatre schémas réseau reprennent les paramètres du catalogue Python", () => {
  const schemas = {
    etat_reseau_local: { properties: {}, required: [] },
    inventaire_reseau_noeud_proxmox: {
      properties: { noeud: { type: "string", description: "Nom du nœud Proxmox visible." } },
      required: ["noeud"],
    },
    inventaire_reseau_invite_proxmox: {
      properties: {
        vmid: {
          type: "integer", minimum: 1, maximum: 9007199254740991,
          description: "Identifiant entier strictement positif de l’invité.",
        },
        observer: {
          type: "boolean", default: false,
          description: "Demande explicitement l’observation des interfaces.",
        },
      },
      required: ["vmid"],
    },
    audit_mac_proxmox: { properties: {}, required: [] },
  };

  for (const [nom, schema] of Object.entries(schemas)) {
    const outil = definitionsOutils.find((definition) => definition.function.name === nom);
    assert.ok(outil);
    assert.deepEqual(outil.function.parameters, {
      type: "object", ...schema, additionalProperties: false,
    });
  }
});

const nomInvite = "inventaire_reseau_invite_proxmox";
const nomNoeud = "inventaire_reseau_noeud_proxmox";

test("les paramètres réseau invalides sont refusés avant le pont", async () => {
  const pont = {
    async executer(): Promise<ToolResult> {
      assert.fail("Un appel invalide a atteint le pont.");
    },
  };
  const cas: ToolExecution[] = [
    { name: "etat_reseau_local", arguments: { observer: true } },
    { name: "audit_mac_proxmox", arguments: { delai: 1 } },
    { name: "audit_mac_proxmox", arguments: { concurrence: 4 } },
    { name: nomNoeud, arguments: {} },
    { name: nomNoeud, arguments: { noeud: "pve-exemple", observer: true } },
    { name: nomInvite, arguments: {} },
    { name: nomInvite, arguments: { vmid: 101, noeud: "pve-exemple" } },
    ...["", ".", "..", "pve/exemple", "n".repeat(254), "pve-exemple\n", "nœud", 2].map(
      (noeud) => ({ name: nomNoeud, arguments: { noeud } }),
    ),
    ...[true, false, "101", null, 0, -1, 101.5, Number.MAX_SAFE_INTEGER + 1, Infinity, NaN].map(
      (vmid) => ({ name: nomInvite, arguments: { vmid } }),
    ),
    ...[0, 1, "true", null, undefined].map(
      (observer) => ({ name: nomInvite, arguments: { vmid: 101, observer } }),
    ),
  ];

  for (const execution of cas) {
    const resultat = await executerOutil(pont, execution);
    assert.equal(resultat.success, false);
    assert.equal(resultat.error?.type, "ParametresInvalides");
  }
});

test("les outils réseau transmettent les arguments et préservent les résultats structurés", async () => {
  const appels: ToolExecution[] = [];
  const reponse: ToolResult = {
    success: true,
    result: { statut: "partielle", diagnostics: [{ code: "permissions" }] },
  };
  const pont = {
    async executer(execution: ToolExecution): Promise<ToolResult> {
      appels.push(execution);
      return reponse;
    },
  };

  const argumentsSansObservation = { vmid: 101.0 };
  for (const execution of [
    { name: "etat_reseau_local", arguments: {} },
    { name: nomNoeud, arguments: { noeud: "pve.exemple_1" } },
    { name: nomInvite, arguments: argumentsSansObservation },
    { name: nomInvite, arguments: { vmid: Number.MAX_SAFE_INTEGER, observer: true } },
    { name: nomInvite, arguments: { vmid: 101, observer: false } },
  ]) {
    assert.equal(await executerOutil(pont, execution), reponse);
  }

  assert.deepEqual(argumentsSansObservation, { vmid: 101 });
  assert.deepEqual(appels, [
    { name: "etat_reseau_local", arguments: {} },
    { name: nomNoeud, arguments: { noeud: "pve.exemple_1" } },
    { name: nomInvite, arguments: { vmid: 101, observer: false } },
    { name: nomInvite, arguments: { vmid: Number.MAX_SAFE_INTEGER, observer: true } },
    { name: nomInvite, arguments: { vmid: 101, observer: false } },
  ]);
});

test("un audit MAC explicite transmet les diagnostics assainis du pont", async () => {
  const appels: ToolExecution[] = [];
  const reponse: ToolResult = {
    success: false,
    error: { type: "RuntimeError", message: "La collecte interne des adresses MAC Proxmox a échoué." },
  };
  const pont = {
    async executer(execution: ToolExecution): Promise<ToolResult> {
      appels.push(execution);
      return reponse;
    },
  };
  const appel = { name: "audit_mac_proxmox", arguments: {} };
  assert.equal(await executerOutil(pont, appel), reponse);
  assert.deepEqual(appels, [appel]);
});

test("une exécution d'outil peut contenir des arguments", () => {
  const execution: ToolExecution = {
    name: "heure_dans",
    arguments: {
      minutes: 30,
    },
  };

  assert.equal(execution.name, "heure_dans");
  assert.deepEqual(execution.arguments, {
    minutes: 30,
  });
});

test("un résultat d'outil peut représenter un succès", () => {
  const resultat: ToolResult = {
    success: true,
    result: {
      valeur: "résultat de test",
    },
  };

  assert.equal(resultat.success, true);
  assert.deepEqual(resultat.result, {
    valeur: "résultat de test",
  });
});

test("un résultat d'outil peut représenter une erreur", () => {
  const resultat: ToolResult = {
    success: false,
    error: {
      type: "ErreurTest",
      message: "Erreur de test",
    },
  };

  assert.equal(resultat.success, false);
  assert.deepEqual(resultat.error, {
    type: "ErreurTest",
    message: "Erreur de test",
  });
});

test("un outil connu peut être exécuté par Python", async () => {
  const pont = new PontPython();

  pont.démarrer();

  try {
    const resultat = await executerOutil(
      pont,
      {
        name: "heure_actuelle",
        arguments: {},
      },
    );

    assert.equal(resultat.success, true);
    assert.equal(typeof resultat.result, "string");
  } finally {
    pont.arrêter();
  }
});

test("un outil Python peut recevoir des arguments depuis TypeScript", async () => {
  const pont = new PontPython();

  pont.démarrer();

  try {
    const resultat = await executerOutil(
      pont,
      {
        name: "heure_dans",
        arguments: {
          minutes: 30,
        },
      },
    );

    assert.equal(resultat.success, true);
    assert.equal(typeof resultat.result, "string");
  } finally {
    pont.arrêter();
  }
});

test("un outil inconnu retourne une erreur", async () => {
  const pont = new PontPython();

  const resultat = await executerOutil(
    pont,
    {
      name: "outil_inexistant",
      arguments: {},
    },
  );

  assert.equal(resultat.success, false);
  assert.deepEqual(resultat.error, {
    type: "OutilInconnu",
    message: 'L outil "outil_inexistant" n existe pas.',
  });
});

test("un même pont Python peut exécuter plusieurs outils successivement", async () => {
  const pont = new PontPython();

  pont.démarrer();

  try {
    const premier = await pont.executer({
      name: "heure_actuelle",
      arguments: {},
    });

    const second = await pont.executer({
      name: "heure_dans",
      arguments: {
        minutes: 30,
      },
    });

    assert.equal(premier.success, true);
    assert.equal(typeof premier.result, "string");

    assert.equal(second.success, true);
    assert.equal(typeof second.result, "string");
  } finally {
    pont.arrêter();
  }
});

test("le pont Python refuse une exécution avant son démarrage", async () => {
  const pont = new PontPython();

  await assert.rejects(
    pont.executer({
      name: "heure_actuelle",
      arguments: {},
    }),
    {
      message: "Le pont Python n est pas démarré.",
    },
  );
});

test("le pont Python refuse une deuxième exécution pendant une exécution en attente", async () => {
  const pont = new PontPython();

  pont.démarrer();

  try {
    const premiere = pont.executer({
      name: "heure_actuelle",
      arguments: {},
    });

    await assert.rejects(
      pont.executer({
        name: "heure_dans",
        arguments: {
          minutes: 30,
        },
      }),
      {
        message: "Une exécution Python est déjà en attente.",
      },
    );

    const resultat = await premiere;

    assert.equal(resultat.success, true);
  } finally {
    pont.arrêter();
  }
});

test("le pont Python peut être redémarré après un arrêt", async () => {
  const pont = new PontPython();

  pont.démarrer();

  const premier = await pont.executer({
    name: "heure_actuelle",
    arguments: {},
  });

  assert.equal(premier.success, true);

  pont.arrêter();

  pont.démarrer();

  try {
    const second = await pont.executer({
      name: "heure_dans",
      arguments: {
        minutes: 30,
      },
    });

    assert.equal(second.success, true);
    assert.equal(typeof second.result, "string");
  } finally {
    pont.arrêter();
  }
});

test("le pont Python signale l arrêt du processus pendant une exécution", async () => {
  const pont = new PontPython();

  pont.démarrer();

  const execution = pont.executer({
    name: "heure_actuelle",
    arguments: {},
  });

  pont.arrêter();

  await assert.rejects(
    execution,
    /Le processus Python a été arrêté pendant une exécution\./,
  );
});
test("le pont masque une ligne JSON invalide et accepte la requête suivante", {
  timeout: 10_000,
}, async (contexte) => {
  const script = `
import json
import sys

for numero, ligne in enumerate(sys.stdin):
    json.loads(ligne)
    if numero == 0:
        print('{"result": NaN, "texte": "marqueur-confidentiel-fictif"}', flush=True)
    else:
        print(json.dumps({"success": True, "result": "réponse suivante"}), flush=True)
`;

  const spawn = processusEnfants.spawn;
  const lancement = contexte.mock.method(
    processusEnfants,
    "spawn",
    (commande: string, argumentsPython: string[]) => {
      assert.deepEqual(argumentsPython, ["-m", "labpilot.bridge"]);
      return spawn(commande, ["-c", script], {
        env: { PYTHONDONTWRITEBYTECODE: "1" },
        timeout: 5_000,
      });
    },
  );
  syncBuiltinESMExports();

  const pont = new PontPython();
  const requete = { name: "heure_actuelle", arguments: {} };
  try {
    pont.démarrer();
    await assert.rejects(pont.executer(requete), {
      message: "La réponse Python n est pas un JSON valide.",
    });
    assert.deepEqual(await pont.executer(requete), {
      success: true,
      result: "réponse suivante",
    });
    assert.equal(lancement.mock.callCount(), 1);
  } finally {
    pont.arrêter();
    lancement.mock.restore();
    syncBuiltinESMExports();
  }
});
