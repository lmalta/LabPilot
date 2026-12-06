import { mkdirSync } from "node:fs";
import { OLLAMA_MODEL } from "./configuration.js";
import { DepotConversationsSQLite } from "./depot-conversations-sqlite.js";
import { OllamaClient, validerConfigurationOllama } from "./ollama.js";
import { Orchestrateur } from "./orchestrateur.js";
import { PontPython } from "./pont-python.js";
import { ServiceConversations } from "./service-conversations.js";
import { lancerTerminal } from "./terminal.js";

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
