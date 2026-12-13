import { fileURLToPath } from "node:url";
import assert from "node:assert/strict";
import processusEnfants from "node:child_process";
import { syncBuiltinESMExports } from "node:module";
import { devNull } from "node:os";
import test from "node:test";
import { PontPython } from "../../src/bridge/pont-python.js";
import type { Message, MessageAssistant } from "../../src/commun/types.js";

const jetonFictif = "jeton-fictif-contrat-home-assistant";
const motifFictif = "motif-sensible-fictif-503";
const corpsFictif = "corps-sensible-fictif-503";

const demarragePython = `
import sys
from email.message import Message
from io import BytesIO
from urllib.error import HTTPError
from urllib.request import AbstractHTTPHandler
from unittest.mock import patch

from labpilot.bridge.bridge import main

jeton, motif, corps = sys.argv[1:]
url = "https://home-assistant.example/api/config"

def repondre_503(gestionnaire, connexion, requete, **options):
    assert requete.full_url == url
    assert requete.get_method() == "GET"
    assert requete.get_header("Authorization") == f"Bearer {jeton}"
    raise HTTPError(url, 503, motif, Message(), BytesIO(corps.encode()))

with patch.object(AbstractHTTPHandler, "do_open", autospec=True,
                  side_effect=repondre_503) as transport:
    main()
    transport.assert_called_once()
`;

test("une erreur Home Assistant traverse le pont et laisse Python exécuter l'outil suivant", {
  timeout: 15_000,
}, async (contexte) => {
  const cheminDotenv = process.env.DOTENV_CONFIG_PATH;
  process.env.DOTENV_CONFIG_PATH = devNull;
  const { Orchestrateur } = await import("../../src/agent/orchestrateur.js").finally(() => {
    if (cheminDotenv === undefined) {
      delete process.env.DOTENV_CONFIG_PATH;
    } else {
      process.env.DOTENV_CONFIG_PATH = cheminDotenv;
    }
  });

  const spawn = processusEnfants.spawn;
  let fermeture: Promise<{ code: number | null; signal: NodeJS.Signals | null }> | undefined;
  const lancement = contexte.mock.method(
    processusEnfants,
    "spawn",
    (commande: string, argumentsPython: string[], options: { cwd: string }) => {
      const racine = fileURLToPath(new URL("../../..", import.meta.url)).replace(/\/$/, "");
      assert.equal(commande, fileURLToPath(new URL("../../../.venv/bin/python", import.meta.url)));
      assert.equal(options.cwd, racine);
      assert.deepEqual(argumentsPython, ["-m", "labpilot.bridge"]);
      assert.equal(fermeture, undefined, "Un seul processus Python doit être lancé.");
      const processus = spawn(
        commande,
        ["-c", demarragePython, jetonFictif, motifFictif, corpsFictif],
        {
          cwd: options.cwd,
          env: {
            PYTHON_DOTENV_DISABLED: "1",
            PYTHONDONTWRITEBYTECODE: "1",
            HOME_ASSISTANT_URL: "https://home-assistant.example",
            HOME_ASSISTANT_TOKEN: jetonFictif,
          },
          timeout: 10_000,
          killSignal: "SIGKILL",
        },
      );
      fermeture = new Promise((resoudre) => {
        processus.once("close", (code, signal) => resoudre({ code, signal }));
      });
      return processus;
    },
  );
  syncBuiltinESMExports();

  const pont = new PontPython();
  const reponseFinale = "Home Assistant est indisponible. L’heure a été obtenue.";
  let appelsOllama = 0;
  const ollama = {
    async chat(messages: Message[]): Promise<MessageAssistant> {
      appelsOllama += 1;
      if (appelsOllama === 1) {
        return {
          role: "assistant",
          content: "",
          tool_calls: [
            { function: { name: "etat_home_assistant", arguments: {} } },
            { function: { name: "heure_actuelle", arguments: {} } },
          ],
        };
      }

      assert.equal(appelsOllama, 2);
      const outils = messages.filter((message) => message.role === "tool");
      assert.deepEqual(outils.map((message) => message.tool_name), [
        "etat_home_assistant", "heure_actuelle",
      ]);

      const [homeAssistant, heureActuelle] = outils;
      assert.ok(homeAssistant && heureActuelle);
      const historique = JSON.stringify(messages);
      for (const marqueur of [jetonFictif, motifFictif, corpsFictif]) {
        assert.ok(!historique.includes(marqueur));
      }
      assert.deepEqual(JSON.parse(homeAssistant.content), {
        success: false,
        error: {
          type: "RuntimeError",
          message: "Erreur HTTP lors de la consultation de Home Assistant.",
        },
      });

      const heure = JSON.parse(heureActuelle.content);
      assert.equal(heure.success, true);
      assert.equal(typeof heure.result, "string");
      assert.match(heure.result, /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}/);
      assert.ok(Number.isFinite(Date.parse(heure.result)));

      return { role: "assistant", content: reponseFinale };
    },
  };

  try {
    pont.démarrer();
    const resultat = await new Orchestrateur(pont, ollama).traiter([
      { role: "user", content: "Vérifie Home Assistant puis donne l’heure." },
    ]);

    assert.deepEqual(resultat, { role: "assistant", content: reponseFinale });
    assert.equal(appelsOllama, 2);
    assert.equal(lancement.mock.callCount(), 1);
  } finally {
    pont.arrêter();
    lancement.mock.restore();
    syncBuiltinESMExports();
    await fermeture;
  }
  assert.deepEqual(await fermeture, { code: 0, signal: null });
});
