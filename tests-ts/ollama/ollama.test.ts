import assert from "node:assert/strict";
import test from "node:test";
import { PontPython } from "../../src/bridge/pont-python.js";
import { executerOutil } from "../../src/outils/outils.js";
import { convertirResultatEnMessageOutil, convertirToolCallEnExecution, OllamaClient } from "../../src/ollama/ollama.js";
import { Orchestrateur } from "../../src/agent/orchestrateur.js";
import type { Message } from "../../src/commun/types.js";
import {
  HistoriqueMessages,
} from "../../src/conversations/historique.js";

test("Ollama demande l utilisation d un outil", async () => {
  const ollama = new OllamaClient();

  const message = await ollama.chat([
    {
      role: "user",
      content: "Donne-moi l état actuel du système.",
    },
  ]);

  assert.equal(message.role, "assistant");
  assert.ok(
    message.tool_calls !== undefined,
    "Ollama doit demander l utilisation d un outil.",
  );
  assert.ok(message.tool_calls.length > 0);
  assert.equal(
    message.tool_calls[0]?.function.name,
    "etat_systeme",
  );
});

test("Ollama retourne une réponse finale", async () => {
  const ollama = new OllamaClient();

  const message = await ollama.chat([
    {
      role: "user",
      content: "Réponds uniquement par le mot OK.",
    },
  ]);

  assert.equal(message.role, "assistant");
  assert.equal(typeof message.content, "string");
  assert.notEqual(message.content.length, 0);
});

test("Ollama transmet les arguments d un outil", async () => {
  const ollama = new OllamaClient();

  const message = await ollama.chat([
    {
      role: "user",
      content:
        "Quelle heure sera-t-il dans exactement 30 minutes ? Utilise l outil heure_dans.",
    },
  ]);

  assert.equal(message.role, "assistant");
  assert.ok(
    message.tool_calls !== undefined,
    "Ollama doit demander l utilisation d un outil.",
  );
  assert.ok(message.tool_calls.length > 0);

  const appel = message.tool_calls[0];

  assert.ok(appel !== undefined);
  assert.equal(appel.function.name, "heure_dans");
  assert.equal(appel.function.arguments["minutes"], 30);
});

test("Un appel d outil Ollama devient une exécution LabPilot", () => {
  const appel = {
    function: {
      name: "heure_dans",
      arguments: {
        minutes: 30,
      },
    },
  };

  const execution = convertirToolCallEnExecution(appel);

  assert.deepEqual(execution, {
    name: "heure_dans",
    arguments: {
      minutes: 30,
    },
  });
});

test("Un outil demandé par Ollama peut être exécuté par LabPilot", async () => {
  const ollama = new OllamaClient();
  const pont = new PontPython();

  pont.démarrer();

  try {
    const message = await ollama.chat([
      {
        role: "user",
        content: "Donne-moi l état actuel du système.",
      },
    ]);

    assert.equal(message.role, "assistant");
    assert.ok(message.tool_calls !== undefined);
    assert.ok(message.tool_calls.length > 0);

    const appel = message.tool_calls[0];

    assert.ok(appel !== undefined);

    const execution = convertirToolCallEnExecution(appel);
    const resultat = await executerOutil(pont, execution);

    assert.equal(resultat.success, true);
    assert.ok(resultat.result !== undefined);
  } finally {
    pont.arrêter();
  }
});

test("L orchestrateur exécute un appel d outil", async () => {
    const pont = new PontPython();
    const ollama = new OllamaClient();
    const orchestrateur = new Orchestrateur(pont, ollama);

  pont.démarrer();

  try {
    const resultat = await orchestrateur.executerAppelOutil({
      role: "assistant",
      content: "",
      tool_calls: [
        {
          function: {
            name: "etat_systeme",
            arguments: {},
          },
        },
      ],
    });

    assert.equal(resultat.success, true);
    assert.ok(resultat.result !== undefined);
  } finally {
    pont.arrêter();
  }
});

test("Un résultat d outil devient un message Ollama", () => {
  const resultat = convertirResultatEnMessageOutil(
    "etat_systeme",
    {
      systeme: "Linux",
      charge: 12,
    },
  );

  assert.deepEqual(resultat, {
    role: "tool",
    tool_name: "etat_systeme",
    content: JSON.stringify({
      systeme: "Linux",
      charge: 12,
    }),
  });
});

test("L orchestrateur obtient une réponse finale après un outil", async () => {
  const pont = new PontPython();
  const ollama = new OllamaClient();
  const orchestrateur = new Orchestrateur(
    pont,
    ollama,
  );

  pont.démarrer();

  try {
    const reponse =
      await orchestrateur.traiter([
        {
          role: "user",
          content:
            "Donne-moi l état actuel du système.",
        },
      ]);

    assert.equal(reponse.role, "assistant");
    assert.equal(
      reponse.tool_calls,
      undefined,
      "La réponse finale ne doit plus demander d outil.",
    );
    assert.notEqual(reponse.content.length, 0);
  } finally {
    pont.arrêter();
  }
});

test("L orchestrateur limite le nombre d itérations", async () => {
  const pont = new PontPython();

  const ollama = {
    chat: async (_messages: Message[]) => ({
      role: "assistant" as const,
      content: "",
      tool_calls: [
        {
          function: {
            name: "heure_actuelle",
            arguments: {},
          },
        },
      ],
    }),
  } as OllamaClient;

  const orchestrateur = new Orchestrateur(
    pont,
    ollama,
  );

  pont.démarrer();

  try {
    await assert.rejects(
      orchestrateur.traiter([
        {
          role: "user",
          content:
            "Utilise un outil et continue à utiliser des outils sans jamais répondre.",
        },
      ]),
      /limite/i,
    );
  } finally {
    pont.arrêter();
  }
});

test("l orchestrateur transmet le résultat de etat_systeme à Ollama", async () => {
  const messagesRecus: Message[][] = [];

  const ollama = {
    chat: async (messages: Message[]) => {
      messagesRecus.push(messages);

      if (messagesRecus.length === 1) {
        return {
          role: "assistant" as const,
          content: "",
          tool_calls: [
            {
              function: {
                name: "etat_systeme",
                arguments: {},
              },
            },
          ],
        };
      }

      const messageOutil = messages[messages.length - 1];

      assert.equal(messageOutil?.role, "tool");
      assert.equal(messageOutil?.tool_name, "etat_systeme");

      const resultat = JSON.parse(messageOutil.content) as {
        success: boolean;
        result?: {
          nom_machine?: string;
          systeme?: string;
        };
      };

      assert.equal(resultat.success, true);
      assert.equal(resultat.result?.nom_machine, "testGPU");
      assert.equal(resultat.result?.systeme, "Linux");

      return {
        role: "assistant" as const,
        content: "État du système vérifié.",
      };
    },
  } as OllamaClient;

  const pont = new PontPython();
  pont.démarrer();

  try {
    const orchestrateur = new Orchestrateur(pont, ollama);

    const resultat = await orchestrateur.traiter([
      {
        role: "user",
        content: "Quel est l'état de mon serveur ?",
      },
    ]);

    assert.equal(resultat.content, "État du système vérifié.");
    assert.equal(messagesRecus.length, 2);
  } finally {
    pont.arrêter();
  }
});

test("l orchestrateur conserve l historique entre plusieurs appels Ollama", async () => {
  const messagesRecus: Message[][] = [];

  const ollama = {
    chat: async (messages: Message[]) => {
      messagesRecus.push(messages);

      if (messagesRecus.length === 1) {
        return {
          role: "assistant" as const,
          content: "",
          tool_calls: [
            {
              function: {
                name: "heure_actuelle",
                arguments: {},
              },
            },
          ],
        };
      }

      return {
        role: "assistant" as const,
        content: "Il est actuellement 12h00.",
      };
    },
  } as OllamaClient;

  const pont = new PontPython();
  pont.démarrer();

  const orchestrateur = new Orchestrateur(
    pont,
    ollama,
  );

  const resultat = await orchestrateur.traiter([
    {
      role: "user",
      content: "Quelle heure est-il ?",
    },
  ]);

  pont.arrêter();

  assert.equal(
    resultat.content,
    "Il est actuellement 12h00.",
  );

  assert.equal(messagesRecus.length, 2);

  assert.deepEqual(messagesRecus[0], [
    {
      role: "user",
      content: "Quelle heure est-il ?",
    },
  ]);

  assert.equal(messagesRecus[1]?.length, 3);

  assert.deepEqual(messagesRecus[1]?.[0], {
    role: "user",
    content: "Quelle heure est-il ?",
  });

  assert.equal(messagesRecus[1]?.[1]?.role, "assistant");
  assert.equal(messagesRecus[1]?.[2]?.role, "tool");
});

test("l orchestrateur peut utiliser un historique existant", async () => {
  const pont = new PontPython();

  pont.démarrer();

  let messagesRecus: Message[] = [];

  const ollama = {
    chat: async (messages: Message[]) => {
      messagesRecus = messages;

      return {
        role: "assistant" as const,
        content: "Réponse depuis l historique.",
      };
    },
  } as OllamaClient;

  const historique =
    new HistoriqueMessages();

  historique.ajouter({
    role: "user",
    content: "Message déjà présent.",
  });

  const orchestrateur =
    new Orchestrateur(
      pont,
      ollama,
    );

  const reponse =
    await orchestrateur.traiter(
      [],
      historique,
    );

  assert.equal(
    reponse.content,
    "Réponse depuis l historique.",
  );

  assert.deepEqual(
    messagesRecus,
    [
      {
        role: "user",
        content: "Message déjà présent.",
      },
    ],
  );

  pont.arrêter();
});

test("l orchestrateur exécute tous les outils demandés dans une même réponse", async () => {
  const messagesRecus: Message[][] = [];

  const ollama = {
    chat: async (messages: Message[]) => {
      messagesRecus.push(messages);

      if (messagesRecus.length === 1) {
        return {
          role: "assistant" as const,
          content: "",
          tool_calls: [
            {
              function: {
                name: "etat_systeme",
                arguments: {},
              },
            },
            {
              function: {
                name: "etat_gpu",
                arguments: {},
              },
            },
          ],
        };
      }

      const messagesOutils = messages.filter(
        (message) => message.role === "tool",
      );

      assert.deepEqual(
        messagesOutils.map((message) => message.tool_name),
        ["etat_systeme", "etat_gpu"],
      );

      for (const message of messagesOutils) {
        const resultat = JSON.parse(message.content) as {
          success: boolean;
        };

        assert.equal(resultat.success, true);
      }

      return {
        role: "assistant" as const,
        content: "Les deux outils ont été exécutés.",
      };
    },
  } as OllamaClient;

  const pont = new PontPython();
  pont.démarrer();

  try {
    const orchestrateur = new Orchestrateur(pont, ollama);

    const resultat = await orchestrateur.traiter([
      {
        role: "user",
        content: "Donne-moi l'état du système et du GPU.",
      },
    ]);

    assert.equal(
      resultat.content,
      "Les deux outils ont été exécutés.",
    );
    assert.equal(messagesRecus.length, 2);
  } finally {
    pont.arrêter();
  }
});

test("l orchestrateur transmet une erreur d outil et poursuit les autres appels", async () => {
  const messagesRecus: Message[][] = [];

  const ollama = {
    chat: async (messages: Message[]) => {
      messagesRecus.push(messages);

      if (messagesRecus.length === 1) {
        return {
          role: "assistant" as const,
          content: "",
          tool_calls: [
            {
              function: {
                name: "outil_inexistant",
                arguments: {},
              },
            },
            {
              function: {
                name: "etat_systeme",
                arguments: {},
              },
            },
          ],
        };
      }

      const messagesOutils = messages.filter(
        (message) => message.role === "tool",
      );

      assert.deepEqual(
        messagesOutils.map((message) => message.tool_name),
        ["outil_inexistant", "etat_systeme"],
      );

      const erreur = JSON.parse(
        messagesOutils[0]!.content,
      ) as {
        success: boolean;
        error?: { type: string };
      };

      assert.equal(erreur.success, false);
      assert.equal(erreur.error?.type, "OutilInconnu");

      const resultatSysteme = JSON.parse(
        messagesOutils[1]!.content,
      ) as {
        success: boolean;
      };

      assert.equal(resultatSysteme.success, true);

      return {
        role: "assistant" as const,
        content: "Erreur signalée, second outil exécuté.",
      };
    },
  } as OllamaClient;

  const pont = new PontPython();
  pont.démarrer();

  try {
    const orchestrateur = new Orchestrateur(pont, ollama);

    const resultat = await orchestrateur.traiter([
      {
        role: "user",
        content: "Teste un outil invalide puis l'état système.",
      },
    ]);

    assert.equal(
      resultat.content,
      "Erreur signalée, second outil exécuté.",
    );
    assert.equal(messagesRecus.length, 2);
  } finally {
    pont.arrêter();
  }
});
