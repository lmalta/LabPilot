import { mkdirSync } from "node:fs";
import { OLLAMA_MODEL } from "./commun/configuration.js";
import { DepotConversationsSQLite } from "./conversations/depot-conversations-sqlite.js";
import { OllamaClient, validerConfigurationOllama } from "./ollama/ollama.js";
import { Orchestrateur } from "./agent/orchestrateur.js";
import { PontPython } from "./bridge/pont-python.js";
import { ServiceConversations } from "./conversations/service-conversations.js";
import { lancerTerminal } from "./interface/terminal.js";

async function main(): Promise<void> {
  validerConfigurationOllama();
  if (OLLAMA_MODEL.includes("<") || OLLAMA_MODEL.trim() === "") {
    throw new Error("Modèle Ollama invalide. Vérifie OLLAMA_MODEL dans .env.");
  }

  mkdirSync("data", { recursive: true });

  const depot = new DepotConversationsSQLite();
  const pont = new PontPython();

  try {
    const ollama = new OllamaClient();
    const orchestrateur = new Orchestrateur(pont, ollama);
    const service = new ServiceConversations(depot, orchestrateur);

    pont.démarrer();
    await lancerTerminal(service);
  } finally {
    pont.arrêter();
    depot.fermer();
  }
}

main().catch((erreur: unknown) => {
  console.error(
    "Impossible de démarrer LabPilot :",
    erreur instanceof Error ? erreur.message : "Erreur inattendue.",
  );
  process.exitCode = 1;
});
